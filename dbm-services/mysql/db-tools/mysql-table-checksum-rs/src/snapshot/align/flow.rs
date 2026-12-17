//! 对齐流程的编排：一轮对齐 = 停同步 → source 开快照 → 各 target 追位点并开快照。
//!
//! 这一层不含任何版本或后端差异，两类差异都收敛在 `sync` 里。

use super::sync;
use super::take_snapshot;
use crate::db;
use anyhow::Result;
use futures::future::join_all;
use sqlx::AssertSqlSafe;
use tracing::{error, instrument};

/// 跑一轮对齐；失败时清理现场（KILL 快照连接 + 恢复同步）后把错误交给上层重试。
#[instrument(skip_all, fields(source_host = %source_wc.host, source_port = %source_wc.port), ret(level = "debug"), err)]
pub(super) async fn attempt_align(
    source_wc: &mut db::WrapConn,
    lead_target_wc: &mut db::WrapConn,
    other_target_wcs: &mut [db::WrapConn],
) -> Result<tokio::time::Instant> {
    match do_align(source_wc, lead_target_wc, other_target_wcs).await {
        Ok(()) => Ok(tokio::time::Instant::now()),
        Err(e) => {
            let mut all = vec![lead_target_wc];
            all.extend(other_target_wcs.iter_mut());
            let _ = align_safe_guard(source_wc, &mut all).await;
            anyhow::bail!("align snapshot failed: {e}")
        }
    }
}

#[instrument(skip_all, fields(source_host = %source_wc.host, source_port = source_wc.port), ret(level = "debug"), err)]
async fn do_align(
    source_wc: &mut db::WrapConn,
    lead_target_wc: &mut db::WrapConn,
    other_target_wcs: &mut [db::WrapConn],
) -> Result<()> {
    let mut all: Vec<&mut db::WrapConn> = vec![lead_target_wc];
    all.extend(other_target_wcs.iter_mut());

    join_all(all.iter_mut().map(|wc| sync::pause_sync(wc)))
        .await
        .into_iter()
        .collect::<Result<Vec<_>>>()?;

    let (log_file, log_pos) = take_snapshot::source(source_wc).await?;

    join_all(
        all.iter_mut()
            .map(|wc| align_target(wc, &log_file, log_pos)),
    )
    .await
    .into_iter()
    .collect::<Result<Vec<_>>>()?;

    Ok(())
}

/// 让单个 target 追到 source 的位点并在该位点开快照。
///
/// 无论中间成败都会恢复同步：对齐失败只是本轮作废，同步停着是线上事故，
/// 因此收尾错误会盖过原始错误。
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
async fn align_target(wc: &mut db::WrapConn, log_file: &str, log_pos: u64) -> Result<()> {
    let result = async {
        sync::catch_up_to(wc, log_file, log_pos).await?;
        sync::wait_caught_up(wc, log_file, log_pos).await?;
        take_snapshot::target(wc).await?;
        Ok::<(), anyhow::Error>(())
    }
    .await;

    match sync::resume_sync(wc).await {
        Ok(()) => result,
        Err(resume_err) => {
            error!(
                "failed to resume sync on {}:{} after align: {resume_err:#}",
                wc.host, wc.port
            );
            match result {
                Ok(()) => Err(resume_err),
                Err(orig) => Err(orig.context(format!(
                    "and failed to resume sync on {}:{}: {resume_err:#}",
                    wc.host, wc.port
                ))),
            }
        }
    }
}

/// 兜底：`KILL` 掉 source 与各 target 的快照连接，并把 target 的同步拉回来。
///
/// 快照连接上的事务/锁随 KILL 一起消失，因此重试前必须换新连接。
#[instrument(skip_all, fields(source_host = %source_wc.host, source_port = source_wc.port), ret(level = "debug"), err)]
async fn align_safe_guard(
    source_wc: &mut db::WrapConn,
    target_wcs: &mut [&mut db::WrapConn],
) -> Result<()> {
    let kill_sql = format!("KILL {}", source_wc.conn_id);
    let _ = sqlx::raw_sql(AssertSqlSafe(kill_sql))
        .execute(&source_wc.pool)
        .await;

    for wc in target_wcs {
        let kill_sql = format!("KILL {}", wc.conn_id);
        let _ = sqlx::raw_sql(AssertSqlSafe(kill_sql))
            .execute(&wc.pool)
            .await;
        // KILL 之后 wc.conn 已失效，恢复走 pool；失败必须落日志，不能静默吞掉
        if let Err(e) = sync::resume_sync(wc).await {
            error!("failed to resume sync on {}:{}: {e:#}", wc.host, wc.port);
        }
    }
    Ok(())
}
