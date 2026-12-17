//! 一轮校验的编排入口。

mod archive;
mod workspace;

use crate::cancel::cancel_token;
use crate::checksum::by_db::checksum_db;
use crate::checksum::report::{DONE_COUNT, SKIPPED_COUNT};
use crate::checksum::result::{MARKER_DB_TBL, delete_sentinel, write_marker};
use crate::throttle::overload_guard;
use crate::{config, db, plan, snapshot};
use anyhow::Result;
use plan::TableChunkIter;
use sqlx::{AssertSqlSafe, Row};
use std::sync::atomic::Ordering;
use std::sync::{LazyLock, Mutex};
use tracing::{error, info};

/// 本轮被后台过载监控中止的原因。
///
/// 用于区分「被中止」与「正常跑完」：中止时必须在 cleanup 之前退出，
/// 否则 `chunk_iter` 会被 DROP，下次启动无法 resume。
static ABORT_REASON: LazyLock<Mutex<Option<String>>> = LazyLock::new(|| Mutex::new(None));

fn set_abort_reason(reason: String) {
    if let Ok(mut slot) = ABORT_REASON.lock() {
        *slot = Some(reason);
    }
}

/// 取出并清空中止原因。
fn take_abort_reason() -> Option<String> {
    ABORT_REASON.lock().ok().and_then(|mut slot| slot.take())
}

pub async fn checksum() -> Result<()> {
    let (source_wp, mut lead_target_wp, mut other_target_wps) = connect_all().await?;

    // 校验被禁用（enable=false）：不跑校验、不建 workspace、不动结果表和进度表，
    // 只在 source + 所有 target 的 `*_history` 写一行标记记录就退出。
    // 这一步要在快照对齐之前：禁用时没必要停从库复制。
    if !config::CHECKSUM_CONFIG().enable {
        let targets = target_refs(&lead_target_wp, &other_target_wps);
        return archive::run_disabled(&source_wp, &targets).await;
    }

    prepare_targets(&source_wp, &mut lead_target_wp, &mut other_target_wps).await?;
    let all_target_wps = target_refs(&lead_target_wp, &other_target_wps);

    workspace::ensure_workspace(&source_wp, &all_target_wps).await?;
    init_local_state().await?;
    workspace::ensure_chunk_iters(&source_wp, &all_target_wps).await?;

    do_checksum(&source_wp, &lead_target_wp, &other_target_wps).await?;

    // 被过载监控中止：必须在 cleanup 之前退出，否则 chunk_iter 会被 DROP，下次无法 resume。
    // （协作式取消让 do_checksum 正常返回，不能把它当成「跑完了」。）
    if let Some(reason) = take_abort_reason() {
        anyhow::bail!("checksum aborted before finishing: {reason}");
    }

    // 必须在 cleanup 之前统计：cleanup 会 DROP chunk_iter 表
    let (tbl_done, tbl_skipped, tbl_total) = count_chunk_iter_status().await?;

    write_markers(&source_wp, &all_target_wps).await?;
    archive_round_if_needed(&source_wp, &all_target_wps).await?;

    cleanup_and_report(tbl_done, tbl_skipped, tbl_total).await
}

/// 建立 source / lead_target / other_targets 的连接池。
async fn connect_all() -> Result<(db::WrapPool, db::WrapPool, Vec<db::WrapPool>)> {
    let source_wp = db::WrapPool::new_source(
        &config::CHECKSUM_CONFIG().source,
        &config::CHECKSUM_CONFIG().username,
        &config::CHECKSUM_CONFIG().password,
    )
    .await?;

    let lead_target_wp = db::WrapPool::new_target(
        &config::CHECKSUM_CONFIG().lead_target,
        &config::CHECKSUM_CONFIG().username,
        &config::CHECKSUM_CONFIG().password,
    )
    .await?;

    let mut other_target_wps = Vec::new();
    for target_addr in &config::CHECKSUM_CONFIG().other_targets {
        other_target_wps.push(
            db::WrapPool::new_target(
                target_addr,
                &config::CHECKSUM_CONFIG().username,
                &config::CHECKSUM_CONFIG().password,
            )
            .await?,
        );
    }
    Ok((source_wp, lead_target_wp, other_target_wps))
}

/// 目标集合的引用视图：第一个是 lead_target，其余是 other_targets。
fn target_refs<'a>(
    lead_target_wp: &'a db::WrapPool,
    other_target_wps: &'a [db::WrapPool],
) -> Vec<&'a db::WrapPool> {
    std::iter::once(lead_target_wp)
        .chain(other_target_wps.iter())
        .collect()
}

/// 有同步关系（`synced=true`）时：解析 DTS 元数据，并等从库与 source 对齐快照。
async fn prepare_targets(
    source_wp: &db::WrapPool,
    lead_target_wp: &mut db::WrapPool,
    other_target_wps: &mut [db::WrapPool],
) -> Result<()> {
    if !config::CHECKSUM_CONFIG().synced {
        return Ok(());
    }
    snapshot::resolve_dts_meta(source_wp, lead_target_wp, other_target_wps).await?;
    let targets = target_refs(lead_target_wp, other_target_wps);
    snapshot::confirm_sync(source_wp, &targets).await?;
    Ok(())
}

/// 本地状态：SQLite 进度库（`chunk_iter`）+ 表名映射。
async fn init_local_state() -> Result<()> {
    let sqlite_pool = plan::create_sqlite_pool().await?;
    config::init_static_sqlite_pool(sqlite_pool)?;
    // CREATE TABLE IF NOT EXISTS 不会给已存在的表加列，升级后老文件需要补列
    plan::ensure_chunk_iter_columns(config::SQLITE_POOL()).await?;
    info!("sqlite pool initialized");

    let table_map = if let Some(table_map_config) = &config::CHECKSUM_CONFIG().table_map_config {
        config::TableMap::new(table_map_config)?
    } else {
        config::TableMap::empty()
    };
    config::init_static_table_map(table_map)?;
    Ok(())
}

/// 本轮跑完后往 source + 所有 target 的结果表各写一行标记记录，并删除部署写入的哨兵行。
///
/// 消费端（DBHA 成功判据、verify、单据轮询）读的是从库，而每条连接都关了 binlog
/// （`sql_log_bin=0`），写操作不会复制，必须各实例都写。
/// 例行轮次随后会被归档进 `*_history`；单据轮次留在 `checksum_{ticket_id}` 当结束标志。
///
/// 哨兵只是为了首次校验前让 DBHA 有结果可查；marker 写入后即失去意义，一并删掉。
/// 顺序不能反：先写 marker 再删哨兵，中间任何一步失败都不会让实例既没哨兵也没 marker。
async fn write_markers(source_wp: &db::WrapPool, target_wps: &[&db::WrapPool]) -> Result<()> {
    for wp in std::iter::once(source_wp).chain(target_wps.iter().copied()) {
        write_marker(&wp.pool)
            .await
            .inspect(|_| {
                info!(
                    "marker `{MARKER_DB_TBL}` written on {}:{}",
                    wp.host, wp.port
                )
            })
            .inspect_err(|e| {
                error!(
                    "write marker `{MARKER_DB_TBL}` on {}:{} failed: {e}",
                    wp.host, wp.port
                )
            })?;

        let deleted = delete_sentinel(&wp.pool).await.inspect_err(|e| {
            error!(
                "delete sentinel from result table on {}:{} failed: {e}",
                wp.host, wp.port
            )
        })?;
        info!(
            "deleted {deleted} sentinel rows from result table on {}:{}",
            wp.host, wp.port
        );
    }
    Ok(())
}

/// `auto_renew`：本轮结果不留在结果表里，先归档到 `*_history` 再清空。
///
/// 否则上一轮的旧行（尤其是一致后不再重写的行）会被当成当前的不一致。
/// 归档失败直接上抛：此时 chunk_iter 还没清，下次启动仍可续跑 / 重试归档。
async fn archive_round_if_needed(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    if !config::CHECKSUM_CONFIG().auto_renew {
        return Ok(());
    }
    archive::archive_and_clear_results(source_wp, target_wps).await?;
    let history_tbl = format!("{}_history", config::CHECKSUM_CONFIG().workspace.result_tbl);
    info!("results archived to `{history_tbl}` and cleared from result table after this run");
    Ok(())
}

/// 清理 SQLite 进度表 / 关闭 SQLite 连接，并打印本轮汇总。
///
/// 结果表已由 `archive_round_if_needed` 清空，下一轮启动会落到
/// 「进度表不存在 + 结果表为空」分支，因此这里不需要为 auto_renew 保留进度表。
async fn cleanup_and_report(tbl_done: i64, tbl_skipped: i64, tbl_total: i64) -> Result<()> {
    if !config::CHECKSUM_CONFIG().keep_iter_db {
        TableChunkIter::cleanup(config::SQLITE_POOL()).await?;
        info!("chunk_iter table cleaned up");
    } else {
        info!("keep_iter_db is true, skipping table cleanup");
    }
    // 关闭 pool，触发 WAL checkpoint，清除 -wal/-shm 文件
    config::SQLITE_POOL().close().await;

    let done = DONE_COUNT.load(Ordering::Relaxed);
    let skipped = SKIPPED_COUNT.load(Ordering::Relaxed);

    // DONE_COUNT 只统计本次进程处理的 chunk 数，resume 后会从 0 重新计，
    // 单独打印容易被误读成"整轮只跑了这么多 chunk"，因此以 chunk_iter 的表级状态为主。
    println!("done: {tbl_done}/{tbl_total} tables, {done} chunks this run, skipped: {tbl_skipped}");
    info!(
        "done: {tbl_done}/{tbl_total} tables, {done} chunks this run, {skipped} tables skipped this run, {tbl_skipped} skipped in total"
    );
    Ok(())
}

/// 统计 `chunk_iter` 中的表级完成情况，返回 `(done, skipped, total)`。
///
/// `chunk_iter` 每张表一行、主键 `(db, tbl)`，status 在最后一个 chunk 完成后置为 `done`
/// （见 `TableChunkIter::advance`）。因此这里得到的是**整轮**（含多次 resume）的完成度，
/// 与只反映本次进程的 `DONE_COUNT` 互补。
///
/// 未完成的表（`pending` / `doing`）计入 `total` 但不算 `done`，因此 `done < total`
/// 时能直接看出存在未跑完的表。
async fn count_chunk_iter_status() -> Result<(i64, i64, i64)> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    let row: (i64, i64, i64) = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT \
           COALESCE(SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END), 0), \
           COALESCE(SUM(CASE WHEN status = 'skip' THEN 1 ELSE 0 END), 0), \
           COUNT(*) \
         FROM \"{tbl_name}\""
    )))
    .fetch_one(config::SQLITE_POOL())
    .await?;
    Ok(row)
}

async fn do_checksum(
    source_wp: &db::WrapPool,
    lead_target_wp: &db::WrapPool,
    other_target_wps: &[db::WrapPool],
) -> Result<()> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    let rows = sqlx::query(AssertSqlSafe(format!(
        "SELECT DISTINCT db FROM \"{tbl_name}\" WHERE status IN (?, ?) ORDER BY db"
    )))
    .bind(plan::ChunkStatus::Doing)
    .bind(plan::ChunkStatus::Pending)
    .fetch_all(config::SQLITE_POOL())
    .await?;

    // 过载监控放后台任务，用协作式取消（cancel_token）通知主流程，不要用 tokio::select!。
    //
    // select! 的语义是「另一个分支就绪就丢弃这个 future」，而 future 被 drop 时栈上的代码
    // 一行都不会执行 —— 如果丢弃点正好落在对齐的 STOP REPLICA 与 START REPLICA 之间，
    // 从库会永久停在 SQL 线程停止状态（align 内的收尾、release_snapshot 全都跑不到）。
    // 改成后台任务后，checksum_db 只会因为自身返回而结束，所有 guard 才能生效。
    let wp = source_wp.clone();
    tokio::spawn(async move {
        if let Err(e) = overload_guard(&wp).await {
            error!("overload guard aborted this round: {e:#}");
            set_abort_reason(format!("{e:#}"));
            cancel_token().cancel();
        }
    });

    for row in rows {
        if cancel_token().is_cancelled() {
            break;
        }
        let db: String = row.get(0);
        checksum_db(source_wp, lead_target_wp, other_target_wps, &db).await?;
    }

    Ok(())
}
