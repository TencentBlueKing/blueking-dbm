//! 轮询 `SHOW SLAVE|REPLICA STATUS`，直到 SQL 线程执行到目标位点。

use crate::config;
use crate::db;
use anyhow::Result;
use sqlx::Row;
use std::time::Duration;
use tracing::{info, instrument};

/// 位点只能恰好命中，越过说明多追了，同样算失败。
///
/// 每秒轮询一次，正常情况下几轮内就会命中，所以循环内只打成功/失败日志。
#[instrument(
    skip_all,
    fields(
        host = %wc.host,
        port = wc.port,
        position = %format_args!("{log_file}:{log_pos}"),
    ),
    ret(level = "debug"),
    err
)]
pub(in crate::snapshot::align) async fn wait_caught_up(
    wc: &mut db::WrapConn,
    log_file: &str,
    log_pos: u64,
) -> Result<()> {
    // 两套语法只有状态语句与 4 个列名前缀不同，其余判定逻辑完全共用。
    let (show_status, sql_running_col, io_running_col, relay_col, exec_pos_col) = match wc.dialect {
        db::Dialect::MySQL57 => (
            "SHOW SLAVE STATUS",
            "Slave_SQL_Running",
            "Slave_IO_Running",
            "Relay_Master_Log_File",
            "Exec_Master_Log_Pos",
        ),
        db::Dialect::MySQL80 => (
            "SHOW REPLICA STATUS",
            "Replica_SQL_Running",
            "Replica_IO_Running",
            "Relay_Source_Log_File",
            "Exec_Source_Log_Pos",
        ),
    };

    let start_at = tokio::time::Instant::now();

    loop {
        let row = sqlx::raw_sql(show_status).fetch_one(&mut *wc.conn).await?;

        let sql_running: String = row.try_get(sql_running_col)?;
        let io_running: String = row.try_get(io_running_col)?;
        let relay_log_file: String = row.try_get(relay_col)?;
        let exec_log_pos: u64 = row.try_get(exec_pos_col)?;
        let last_io_errno: u32 = row.try_get("Last_IO_Errno")?;
        let last_io_error: String = row.try_get("Last_IO_Error")?;
        let last_sql_errno: u32 = row.try_get("Last_SQL_Errno")?;
        let last_sql_error: String = row.try_get("Last_SQL_Error")?;

        if relay_log_file == log_file && exec_log_pos >= log_pos {
            if exec_log_pos != log_pos {
                anyhow::bail!(
                    "replica overshot target position: expected {}:{}, got {}:{}",
                    log_file,
                    log_pos,
                    relay_log_file,
                    exec_log_pos
                );
            }
            info!("replica caught up to {log_file}:{log_pos}");
            return Ok(());
        }

        if start_at.elapsed()
            > config::CHECKSUM_CONFIG()
                .align_snapshot
                .wait_slave_until_timeout
        {
            anyhow::bail!(
                "replica did not catch up to {}:{} within {:?}, currently at {}:{}",
                log_file,
                log_pos,
                config::CHECKSUM_CONFIG()
                    .align_snapshot
                    .wait_slave_until_timeout,
                relay_log_file,
                exec_log_pos
            );
        }

        if last_io_errno != 0 {
            anyhow::bail!(
                "replica IO thread error {}: {}",
                last_io_errno,
                last_io_error
            );
        }

        if last_sql_errno != 0 {
            anyhow::bail!(
                "replica SQL thread error {}: {}",
                last_sql_errno,
                last_sql_error
            );
        }

        if sql_running.eq_ignore_ascii_case("no") {
            anyhow::bail!(
                "SQL thread stopped at {}:{} before reaching {}:{}",
                relay_log_file,
                exec_log_pos,
                log_file,
                log_pos
            );
        }

        if io_running.eq_ignore_ascii_case("no") {
            anyhow::bail!(
                "IO thread stopped at {}:{} before reaching {}:{}",
                relay_log_file,
                exec_log_pos,
                log_file,
                log_pos
            );
        }

        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}
