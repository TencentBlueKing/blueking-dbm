// `async_main` 里 await 的链路很深，test profile 下 rustc 计算 future 布局会撞默认递归上限。
#![recursion_limit = "256"]

use anyhow::Result;
use clap::Parser;
use mysql_table_checksum_rs::cancel::cancel_token;
use mysql_table_checksum_rs::{checksum, cli, config};
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use time::UtcOffset;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::signal::unix::{SignalKind, signal};
use tracing::{error, info, warn};
use tracing_subscriber::fmt::FormatFields;
use tracing_subscriber::fmt::format::FmtSpan;
use tracing_subscriber::fmt::time::OffsetTime;
use tracing_subscriber::layer::SubscriberExt;
use tracing_subscriber::util::SubscriberInitExt;

fn main() -> Result<()> {
    let local_offset = UtcOffset::current_local_offset().unwrap_or(UtcOffset::UTC);
    let timer = OffsetTime::new(local_offset, time::format_description::well_known::Rfc3339);

    let rt = tokio::runtime::Runtime::new()?;
    rt.block_on(async_main(timer))
}

async fn async_main(
    timer: OffsetTime<time::format_description::well_known::Rfc3339>,
) -> Result<()> {
    let cli_args = cli::Cli::parse();

    if let Some(cmd) = &cli_args.command {
        match cmd {
            cli::Command::GenConfig {
                bk_cloud_id,
                nginx_address,
                port,
                preset,
                ticket_id,
            } => {
                return cli::generate_gen_config(
                    *bk_cloud_id,
                    nginx_address,
                    port,
                    *preset,
                    ticket_id.as_deref(),
                )
                .await;
            }
            cli::Command::ConfigTemplate { preset, ticket_id } => {
                return cli::generate_default_config(*preset, ticket_id.as_deref());
            }
            cli::Command::GrantSql { workspace_db } => {
                return cli::print_grant_sql(workspace_db);
            }
            cli::Command::Reschedule { config, staff } => {
                return cli::reschedule(config, staff).await;
            }
            cli::Command::Terminate => {
                cli::build_config(&cli_args)?;
                return terminate_running().await;
            }
        }
    }

    cli::build_config(&cli_args)?;

    let log_cfg = &config::CHECKSUM_CONFIG().log_config;

    let expanded = shellexpand::tilde(log_cfg.path.as_str());
    std::fs::create_dir_all(expanded.as_ref())?;
    let log_dir = PathBuf::from(expanded.as_ref()).canonicalize()?;

    // 文件名带上 source 的 host+port，避免同机多实例共用日志目录时写进同一个文件
    let cfg = config::CHECKSUM_CONFIG();
    let log_prefix = format!(
        "checksum-{}-{}",
        cfg.source.host.replace([':', '/', '\\'], "_"),
        cfg.source.port
    );

    let file_appender = tracing_appender::rolling::RollingFileAppender::builder()
        .rotation(tracing_appender::rolling::Rotation::DAILY)
        .filename_prefix(log_prefix)
        .filename_suffix("log")
        .max_log_files(7)
        .build(log_dir)?;
    let (non_blocking, _guard) = tracing_appender::non_blocking(file_appender);

    let filter_layer = tracing_subscriber::EnvFilter::new(&log_cfg.level);

    let console_layer = if log_cfg.to_console {
        Some(base_fmt_layer(timer.clone()).with_ansi(true))
    } else {
        None
    };
    let file_layer = tracing_subscriber::fmt::layer()
        .fmt_fields(PlainFields::default())
        .with_timer(timer)
        .with_span_events(FmtSpan::NONE)
        .with_file(true)
        .with_line_number(true)
        .log_internal_errors(false)
        .with_ansi(false)
        .with_writer(non_blocking);

    tracing_subscriber::registry()
        .with(filter_layer)
        .with(console_layer)
        .with(file_layer)
        .init();

    if cfg.inner_role == mysql_table_checksum_rs::config::model::InnerRole::Slave {
        info!("inner_role is slave, nothing to do, exit");
        return Ok(());
    }

    // 只打关键字段：整份 config 的 Debug 里含明文密码，且对用户没有额外信息量
    info!(
        "start: source={}:{} lead_target={}:{} other_targets={} \
         workspace={}.{} iter={} resume={} auto_renew={} with_crc={} chunk_size={}MiB index_order={} level={}",
        cfg.source.host,
        cfg.source.port,
        cfg.lead_target.addr.host,
        cfg.lead_target.addr.port,
        cfg.other_targets.len(),
        cfg.workspace.db,
        cfg.workspace.result_tbl,
        cfg.workspace.chunk_iter_tbl,
        cfg.resume,
        cfg.auto_renew,
        cfg.with_crc,
        cfg.chunk_size / (1024 * 1024),
        cfg.index_order,
        cfg.log_config.level,
    );

    let listener = bind_socket().await?;

    tokio::spawn(run_control_server(listener));

    // 取消是协作式的：第一次信号只置 cancel_token，等当前操作自己收尾（守住复制/锁的清理）；
    // 如果卡在不响应取消的语句上（如等元数据锁的 DDL），再按一次信号就强制退出。
    tokio::spawn(async {
        let mut sigterm = signal(SignalKind::terminate()).unwrap();
        let mut cancelled = false;
        let mut timeout_fired = false;
        loop {
            let signal_name = tokio::select! {
                _ = tokio::signal::ctrl_c() => "SIGINT",
                _ = sigterm.recv() => "SIGTERM",
                _ = tokio::time::sleep(config::CHECKSUM_CONFIG().timeout), if !timeout_fired => {
                    timeout_fired = true;
                    "global timeout"
                }
            };
            if cancelled {
                warn!("received {signal_name} again, force exit");
                std::process::exit(if signal_name == "SIGTERM" { 143 } else { 130 });
            }
            cancelled = true;
            warn!("received {signal_name}, cancelling (press Ctrl+C again to force exit)");
            cancel_token().cancel();
        }
    });

    // 控制 socket 必须先起，stagger 等待期间也能被 terminate 打断
    if cfg.with_jitter_sleep && !stagger_wait(cfg.source.port).await? {
        info!("cancelled during stagger wait, exit");
        return Ok(());
    }

    // 失败也要落盘：无人值守（cron）时 stderr 通常没人看，日志文件里必须留得下原因
    if let Err(e) = checksum::checksum().await {
        error!("checksum failed: {e:#}");
        return Err(e);
    }
    Ok(())
}

const STAGGER_SLOTS: u64 = 4;
const STAGGER_BASE_SECS: u64 = 180;
const STAGGER_JITTER_MOD: u64 = 61;

/// 错峰启动：按 source.port % 4 分 4 组，每组共用一把文件锁，
/// 拿锁后睡 3 分钟 + 0~60 秒随机抖动再释放。
/// 同组实例被串行错开至少 3 分钟，避免 cron 同时拉起整批实例一起压主从。
/// 返回 false 表示等待期间被 cancel_token 取消。
async fn stagger_wait(port: u64) -> Result<bool> {
    let lock_path = format!("/tmp/.dbm_checksum_stagger_{}.lock", port % STAGGER_SLOTS);
    let file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(&lock_path)?;

    loop {
        if file.try_lock().is_ok() {
            break;
        }
        if cancel_token().is_cancelled() {
            return Ok(false);
        }
        info!("checksum stagger wait: {lock_path}");
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(10)) => {}
            _ = cancel_token().cancelled() => return Ok(false),
        }
    }

    let jitter = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| u64::from(d.subsec_nanos()) % STAGGER_JITTER_MOD)
        .unwrap_or(0);
    let interval = Duration::from_secs(STAGGER_BASE_SECS + jitter);
    info!("stagger sleep: {interval:?}");
    tokio::select! {
        _ = tokio::time::sleep(interval) => {}
        _ = cancel_token().cancelled() => {
            let _ = file.unlock();
            return Ok(false);
        }
    }

    let _ = file.unlock();
    Ok(true)
}

fn control_socket_path() -> String {
    // 路径带上 source 的 host+port，否则同机多实例会互相判定为「已在运行」而退出
    let cfg = config::CHECKSUM_CONFIG();
    format!(
        "/tmp/mysql-table-checksum-rs-{}-{}.sock",
        cfg.source.host.replace([':', '/', '\\'], "_"),
        cfg.source.port
    )
}

/// 向运行中的实例发送 terminate，读回它的应答
async fn terminate_running() -> Result<()> {
    let path = control_socket_path();
    let mut stream = UnixStream::connect(&path)
        .await
        .map_err(|e| anyhow::anyhow!("connect {path} failed (instance not running?): {e}"))?;
    stream.write_all(b"terminate\n").await?;

    let mut reader = BufReader::new(stream);
    let mut resp = String::new();
    reader.read_line(&mut resp).await?;
    match resp.trim() {
        "on" => {
            println!("terminate accepted");
            Ok(())
        }
        other => anyhow::bail!("terminate refused: {other}"),
    }
}

async fn bind_socket() -> Result<UnixListener> {
    let path = control_socket_path();
    let l = match UnixListener::bind(&path) {
        Ok(listener) => listener,
        Err(e) if e.kind() == std::io::ErrorKind::AddrInUse => {
            if UnixStream::connect(&path).await.is_ok() {
                anyhow::bail!("another instance is already running: {path}")
            }
            std::fs::remove_file(&path)?;
            UnixListener::bind(&path)?
        }
        Err(e) => return Err(e.into()),
    };
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
    Ok(l)
}

async fn run_control_server(listener: UnixListener) {
    loop {
        let (stream, _) = match listener.accept().await {
            Ok(s) => s,
            Err(e) => {
                error!("control service accept failed: {e}");
                return;
            }
        };
        tokio::spawn(async move {
            let (reader, mut writer) = stream.into_split();
            let mut line = String::new();
            if BufReader::new(reader).read_line(&mut line).await.is_err() {
                return;
            }
            match line.trim() {
                "terminate" => {
                    if config::CHECKSUM_CONFIG().stoppable {
                        let _ = writer.write_all(b"on\n").await;
                        cancel_token().cancel()
                    } else {
                        let _ = writer.write_all(b"refused: not stoppable\n").await;
                    }
                }
                _ => {
                    let _ = writer.write_all(b"unknown command\n").await;
                }
            }
        });
    }
}

fn base_fmt_layer<S>(
    timer: OffsetTime<time::format_description::well_known::Rfc3339>,
) -> tracing_subscriber::fmt::Layer<
    S,
    tracing_subscriber::fmt::format::DefaultFields,
    tracing_subscriber::fmt::format::Format<
        tracing_subscriber::fmt::format::Full,
        OffsetTime<time::format_description::well_known::Rfc3339>,
    >,
>
where
    S: tracing::Subscriber + for<'a> tracing_subscriber::registry::LookupSpan<'a>,
{
    tracing_subscriber::fmt::layer()
        .with_timer(timer)
        .with_span_events(FmtSpan::NONE)
        .with_file(true)
        .with_line_number(true)
        .log_internal_errors(false)
}

/// Newtype wrapper around DefaultFields to get a distinct FormattedFields<T> key.
///
/// tracing-subscriber stores pre-formatted span fields in `FormattedFields<N>`,
/// keyed by the FormatFields type `N`. When two fmt layers share the same `N`
/// (both DefaultFields), the first layer to process on_new_span wins and the
/// second reuses its output — leaking ANSI codes from console into the file layer.
/// Using a separate type here gives the file layer its own storage slot.
#[derive(Default)]
struct PlainFields(tracing_subscriber::fmt::format::DefaultFields);

impl<'writer> FormatFields<'writer> for PlainFields {
    fn format_fields<R: tracing_subscriber::field::RecordFields>(
        &self,
        writer: tracing_subscriber::fmt::format::Writer<'writer>,
        fields: R,
    ) -> std::fmt::Result {
        self.0.format_fields(writer, fields)
    }
}
