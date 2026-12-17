//! target 同步控制的三个动作：停、追到指定位点、恢复。
//!
//! 这里只负责「选后端」，实现分别在：
//! - `mysql`：原生复制（`STOP/START SLAVE|REPLICA`、`SHOW ... STATUS`）
//! - `dts`：DTS 管控接口（stop / start(until) / start）
//!
//! 分派依据是 **target 自己**的 `dts_task` 与 `dialect`，不看 source 的版本：
//! 按 source 版本选实现时，「8.0 源 + 5.7 目标」会给目标端发它不认识的 REPLICA 语法。
//!
//! 注意 `REPLICA` 语法是 8.0.22 才引入的，更早的 8.0.x 会报 1064；
//! 真要支持那一段，得让 `WrapConn` 带上 minor 版本。

mod dts;
mod mysql;

use crate::config;
use crate::db;
use anyhow::Result;
use std::time::Duration;
use tracing::instrument;

/// 停掉 target 的写入来源。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn pause_sync(wc: &mut db::WrapConn) -> Result<()> {
    let dts = wc.dts_master_addr.clone().zip(wc.dts_task.clone());

    tokio::time::timeout(
        config::CHECKSUM_CONFIG()
            .align_snapshot
            .stop_slave_wait_timeout,
        async {
            match dts {
                Some((dts_master_addr, task_meta)) => {
                    dts::pause(&dts_master_addr, &task_meta).await
                }
                None => mysql::pause(wc).await,
            }
        },
    )
    .await??;

    Ok(())
}

/// 让 target 开始追指定 source 位点，追到即停。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn catch_up_to(wc: &mut db::WrapConn, log_file: &str, log_pos: u64) -> Result<()> {
    let dts = wc.dts_master_addr.clone().zip(wc.dts_task.clone());

    tokio::time::timeout(Duration::from_secs(2), async {
        match dts {
            Some((dts_master_addr, task_meta)) => {
                dts::catch_up_to(&dts_master_addr, &task_meta, log_file, log_pos).await
            }
            None => mysql::catch_up_to(wc, log_file, log_pos).await,
        }
    })
    .await??;

    Ok(())
}

/// 轮询直到 target 真的停在指定 source 位点。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn wait_caught_up(
    wc: &mut db::WrapConn,
    log_file: &str,
    log_pos: u64,
) -> Result<()> {
    match wc.dts_master_addr.clone().zip(wc.dts_task.clone()) {
        Some((dts_master_addr, task_meta)) => {
            dts::wait_caught_up(&dts_master_addr, &task_meta, log_file, log_pos).await
        }
        None => mysql::wait_caught_up(wc, log_file, log_pos).await,
    }
}

/// 把同步拉回来并确认它真的在跑。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn resume_sync(wc: &db::WrapConn) -> Result<()> {
    match wc.dts_master_addr.clone().zip(wc.dts_task.clone()) {
        Some((dts_master_addr, task_meta)) => dts::resume(wc, &dts_master_addr, &task_meta).await,
        None => mysql::resume(wc).await,
    }
}
