//! DTS 后端：通过管控接口暂停 / 追位点 / 恢复，并轮询同步位点。
//!
//! 到位判据与原生复制一致：`syncer_position` 必须**恰好**等于目标位点，
//! 且任务已 `Paused`（等价于原生复制 `UNTIL` 到位后停线程）。
//!
//! 文件名可以直接比：`SyncStatusDetail::parse_position` 会把 DTS 的
//! `binlog20000|000001.000956` 还原成 `binlog20000.000956`，与 source 侧同形。

use crate::config;
use crate::db;
use crate::snapshot::dts_api;
use anyhow::Result;
use std::time::Duration;
use tracing::{info, instrument, warn};

/// 拉起同步后的确认次数与间隔，与 `mysql::resume` 保持一致。
const RESTORE_ATTEMPTS: u32 = 3;
const RESTORE_INTERVAL: Duration = Duration::from_millis(500);

#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
    ),
    ret(level = "debug"),
    err
)]
pub(super) async fn pause(
    dts_master_addr: &config::model::Address,
    task_meta: &db::DtsTaskMeta,
) -> Result<()> {
    info!("pause dts task {}", task_meta.task_name);
    dts_api::stop_task(dts_master_addr, task_meta).await
}

#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
        position = %format_args!("{log_file}:{log_pos}"),
    ),
    ret(level = "debug"),
    err
)]
pub(super) async fn catch_up_to(
    dts_master_addr: &config::model::Address,
    task_meta: &db::DtsTaskMeta,
    log_file: &str,
    log_pos: u64,
) -> Result<()> {
    info!(
        "catch up dts task {} to {log_file}:{log_pos}",
        task_meta.task_name
    );
    dts_api::start_task(dts_master_addr, task_meta, Some((log_file, log_pos))).await
}

#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
        position = %format_args!("{log_file}:{log_pos}"),
    ),
    ret(level = "debug"),
    err
)]
pub(super) async fn wait_caught_up(
    dts_master_addr: &config::model::Address,
    task_meta: &db::DtsTaskMeta,
    log_file: &str,
    log_pos: u64,
) -> Result<()> {
    let start_at = tokio::time::Instant::now();

    loop {
        let entry = dts_api::get_sync_status(dts_master_addr, task_meta).await?;
        let detail = &entry.sync_status;

        if let Some((syncer_file, syncer_pos)) = detail.syncer_position()
            && syncer_file == log_file
        {
            if syncer_pos > log_pos {
                anyhow::bail!(
                    "dts task {} overshot target position: expected {log_file}:{log_pos}, \
                     got {syncer_file}:{syncer_pos}",
                    task_meta.task_name
                );
            }
            // 位置到了还要确认任务真停下来：原生复制的 `UNTIL` 一到点就停线程，
            // DTS 的等价信号是 `stage == Paused`。少了这一步，可能在 DTS 还在写的
            // 瞬间就去开快照，快照点越过目标位点，后续全是对不齐的假差异。
            if syncer_pos == log_pos && entry.stage == "Paused" {
                info!(
                    "dts task {} reached {log_file}:{log_pos} and paused (lag={}s)",
                    task_meta.task_name, detail.seconds_behind_master
                );
                return Ok(());
            }
        }

        // 没到点又不在 Running：任务被别的原因停住了，等下去只会白等满超时。
        if entry.stage != "Running" {
            anyhow::bail!(
                "dts task {} on {}:{} is {}, expected Running before reaching {}:{} \
                 (syncer={}, until={:?}, error={})",
                task_meta.task_name,
                dts_master_addr.host,
                dts_master_addr.port,
                entry.stage,
                log_file,
                log_pos,
                detail.syncer_binlog,
                detail.until_position(),
                entry.error_msg.as_deref().unwrap_or("-")
            );
        }

        if start_at.elapsed()
            > config::CHECKSUM_CONFIG()
                .align_snapshot
                .wait_slave_until_timeout
        {
            anyhow::bail!(
                "dts task {} did not catch up to {}:{} within {:?}, currently at {} (lag={}s)",
                task_meta.task_name,
                log_file,
                log_pos,
                config::CHECKSUM_CONFIG()
                    .align_snapshot
                    .wait_slave_until_timeout,
                detail.syncer_binlog,
                detail.seconds_behind_master
            );
        }

        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

/// 恢复同步：`start` 不带位点即「从当前位置继续」，然后回读状态确认 `stage` 回到 Running。
///
/// 必须回读：接口受理了 `start` 不等于任务真的跑起来了。反之如果任务停在
/// `Paused` 且带着上一轮的 until 位点，只发 `start` 能否清掉那个位点也要靠回读确认。
///
/// ## 与原生复制的关键差异（已实测）
///
/// `POST /tasks/{task}/start` 带空体 `{}` 会把 `until_binlog` 清空，任务恢复成普通
/// Running，**不会**像原生复制那样「追到 until 位点后自己停」。所以在 DTS 侧只需要
/// 确认 `stage == Running`，不需要像 `mysql/resume.rs` 那样先 `stop` 再 `start`。
///
/// 原生复制没有这个性质：运行中发 `START SLAVE` 是空操作，until 会一直挂着，追上
/// 位点后 SQL 线程自停且无人恢复 —— 两侧看似对称，处理方式不能合并。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port, task = %task_meta.task_name), ret(level = "debug"), err)]
pub(super) async fn resume(
    wc: &db::WrapConn,
    dts_master_addr: &config::model::Address,
    task_meta: &db::DtsTaskMeta,
) -> Result<()> {
    let mut last: Option<anyhow::Error> = None;

    for attempt in 1..=RESTORE_ATTEMPTS {
        // 首次立刻确认，失败后再退避重发，成功路径不额外引入延迟
        if attempt > 1 {
            tokio::time::sleep(RESTORE_INTERVAL).await;
        }

        if let Err(e) = dts_api::start_task(dts_master_addr, task_meta, None).await {
            let err = e.context("start dts task failed");
            warn!(
                "restore dts task {} on {}:{} attempt {attempt}/{RESTORE_ATTEMPTS} failed: {err:#}",
                task_meta.task_name, wc.host, wc.port
            );
            last = Some(err);
            continue;
        }

        match dts_api::get_sync_status(dts_master_addr, task_meta).await {
            Ok(entry) if entry.stage == "Running" => {
                if attempt > 1 {
                    warn!(
                        "dts task {} on {}:{} recovered after {attempt} attempts",
                        task_meta.task_name, wc.host, wc.port
                    );
                }
                return Ok(());
            }
            Ok(entry) => {
                warn!(
                    "dts task {} on {}:{} still {} after start (attempt {attempt}/{RESTORE_ATTEMPTS}): \
                     syncer={} until={:?} error={}",
                    task_meta.task_name,
                    wc.host,
                    wc.port,
                    entry.stage,
                    entry.sync_status.syncer_binlog,
                    entry.sync_status.until_position(),
                    entry.error_msg.as_deref().unwrap_or("-")
                );
                last = Some(anyhow::anyhow!(
                    "dts task {} is {}, expected Running (syncer={}, until={:?}, error={})",
                    task_meta.task_name,
                    entry.stage,
                    entry.sync_status.syncer_binlog,
                    entry.sync_status.until_position(),
                    entry.error_msg.as_deref().unwrap_or("-")
                ));
            }
            Err(e) => {
                warn!(
                    "cannot read dts sync status of task {} on {}:{}: {e:#}",
                    task_meta.task_name, wc.host, wc.port
                );
                last = Some(e);
            }
        }
    }

    Err(last.unwrap_or_else(|| {
        anyhow::anyhow!(
            "failed to restore dts sync on {}:{} after {RESTORE_ATTEMPTS} attempts",
            wc.host,
            wc.port
        )
    }))
}
