//! 工作区准备与检查：结果表 / 进度表 / 续跑分支。

use crate::checksum::result::SENTINEL_PREDICATE;
use crate::checksum::run::archive::archive_and_clear_results;
use crate::{config, db, plan};
use anyhow::Result;
use plan::TableChunkIter;
use sqlx::AssertSqlSafe;
use tracing::{error, info, instrument};

/// 实例在配置里的角色。
///
/// 报错时只给 host:port 很难和「哪一台」对上：同一台物理机可能跑多个实例、
/// 也可能有多块网卡（管理网 / 业务网各一个 IP）。因此这里显式标出角色，
/// 并把 `@@hostname` / `@@server_id` 一起打出来。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum InstanceRole {
    Source,
    LeadTarget,
    /// 下标与 `other_targets` 里的位置一致。
    OtherTarget(usize),
}

impl std::fmt::Display for InstanceRole {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Source => write!(f, "source"),
            Self::LeadTarget => write!(f, "lead_target"),
            Self::OtherTarget(i) => write!(f, "other_target[{i}]"),
        }
    }
}

/// 按角色列出 source + 所有 target。
///
/// 约定：`target_wps` 第一个是 lead_target，其余是 other_targets（由 `checksum()` 保证）。
fn instance_roles<'a>(
    source_wp: &'a db::WrapPool,
    target_wps: &'a [&'a db::WrapPool],
) -> Vec<(InstanceRole, &'a db::WrapPool)> {
    std::iter::once((InstanceRole::Source, source_wp))
        .chain(target_wps.iter().enumerate().map(|(i, wp)| {
            let role = if i == 0 {
                InstanceRole::LeadTarget
            } else {
                InstanceRole::OtherTarget(i)
            };
            (role, *wp)
        }))
        .collect()
}

/// 所有 pool（source + targets）：CREATE DATABASE IF NOT EXISTS
/// source：
///   resume == false 时 result_tbl 里不能有当前 source 写入的行
///   CREATE TABLE IF NOT EXISTS result_tbl
/// 每个 target：CREATE TABLE IF NOT EXISTS result_tbl
///
/// chunk_iter 已迁移到 SQLite，在 create_sqlite_pool() 中初始化。
///
/// 注意：建库/建表 DDL 必须写 binlog（`exec_ddl_with_binlog`）。A→B→C 链式
/// 复制下校验 A-B，结果库表若不写 binlog，B→C 同步到该表的行事件时下游缺表，
/// 会直接导致 B-C 复制失败。
#[instrument(skip_all, ret(level = "debug"), err)]
pub(super) async fn ensure_workspace(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    let ws = &config::CHECKSUM_CONFIG().workspace;

    create_workspace_db(source_wp, target_wps, &ws.db).await?;

    // resume 检查（仅 MySQL result_tbl）
    // chunk_iter 的检查在 SQLite pool 初始化后、ensure_chunk_iters 中进行
    if !config::CHECKSUM_CONFIG().resume {
        ensure_result_tbl_absent(source_wp, ws).await?;
    }

    // source + 所有 target：建 result 表
    for (role, wp) in instance_roles(source_wp, target_wps) {
        create_result_table(wp, role).await?;
    }

    Ok(())
}

/// 每个实例上 `CREATE DATABASE IF NOT EXISTS`。
async fn create_workspace_db(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
    db_name: &str,
) -> Result<()> {
    let sql = format!("CREATE DATABASE IF NOT EXISTS `{db_name}`");
    for (role, wp) in instance_roles(source_wp, target_wps) {
        wp.exec_ddl_with_binlog(&sql)
            .await
            .inspect(|_| {
                info!(
                    "init {role} workspace db `{db_name}` on {}:{} success",
                    wp.host, wp.port
                )
            })
            .inspect_err(|e| {
                error!(
                    "init {role} workspace db `{db_name}` on {}:{} failed: {e}",
                    wp.host, wp.port
                )
            })?;
    }
    Ok(())
}

/// `resume=false` 时结果表里不能有当前 source 写入的行（只查 source）。
///
/// 表本身可能已由其他 source（如 master 写共享实例 repeater）建好并留有对方的行，
/// 不能因为表存在就拒绝；只检查 `master_ip/master_port` 等于当前 source 的行。
async fn ensure_result_tbl_absent(
    source_wp: &db::WrapPool,
    ws: &config::model::Workspace,
) -> Result<()> {
    let exists = sqlx::query(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ? LIMIT 1",
    )
    .bind(&ws.db)
    .bind(&ws.result_tbl)
    .fetch_optional(&source_wp.pool)
    .await
    .inspect(|x| {
        info!(
            "confirm `{}`.`{}` on {}:{} success: {x:?}",
            ws.db, ws.result_tbl, source_wp.host, source_wp.port
        )
    })
    .inspect_err(|e| {
        error!(
            "confirm `{}`.`{}` on {}:{} failed: {e}",
            ws.db, ws.result_tbl, source_wp.host, source_wp.port
        )
    })?;

    if exists.is_some() {
        let source = &config::CHECKSUM_CONFIG().source;
        let has_own: Option<(i64,)> = sqlx::query_as(AssertSqlSafe(format!(
            "SELECT 1 FROM `{}`.`{}` \
             WHERE master_ip = ? AND master_port = ? AND NOT ({SENTINEL_PREDICATE}) LIMIT 1",
            ws.db, ws.result_tbl
        )))
        .bind(&source.host)
        .bind(source.port)
        .fetch_optional(&source_wp.pool)
        .await?;
        if has_own.is_some() {
            anyhow::bail!(
                "cannot start fresh checksum, workspace table has rows written by this source (use --resume to continue):\n  `{}`.`{}`",
                ws.db,
                ws.result_tbl
            );
        }
    }
    Ok(())
}

/// 结果表 DDL。
fn result_table_ddl(db_name: &str, result_tbl: &str) -> String {
    format!(
        "CREATE TABLE IF NOT EXISTS `{db_name}`.`{result_tbl}` (
  `master_ip` char(32) NOT NULL DEFAULT '0.0.0.0',
  `master_port` int NOT NULL DEFAULT '3306',
  `db` char(64) NOT NULL,
  `tbl` char(64) NOT NULL,
  `chunk` int NOT NULL,
  `chunk_time` float DEFAULT NULL,
  `chunk_index` varchar(200) DEFAULT NULL,
  `lower_boundary` blob,
  `upper_boundary` blob,
  `this_crc` char(40) NOT NULL,
  `this_cnt` int NOT NULL,
  `master_crc` char(40) DEFAULT NULL,
  `master_cnt` int DEFAULT NULL,
  `ts` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`master_ip`,`master_port`,`db`,`tbl`,`chunk`),
  KEY `db_tbl_chunk` (`db`,`tbl`,`chunk`),
  KEY `ts_db_tbl` (`ts`,`db`,`tbl`)
) ENGINE=InnoDB"
    )
}

/// 在单个实例上建结果表。
async fn create_result_table(wp: &db::WrapPool, role: InstanceRole) -> Result<()> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    wp.exec_ddl_with_binlog(&result_table_ddl(&ws.db, &ws.result_tbl))
        .await
        .inspect(|_| {
            info!(
                "init {role} `{}`.`{}` on {}:{} success",
                ws.db, ws.result_tbl, wp.host, wp.port
            )
        })
        .inspect_err(|e| {
            error!(
                "init {role} `{}`.`{}` on {}:{} failed: {e}",
                ws.db, ws.result_tbl, wp.host, wp.port
            )
        })?;
    Ok(())
}

/// 进度表（SQLite `chunk_iter`）的准备：续跑 / 全新开始。
pub(super) async fn ensure_chunk_iters(
    wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    let table_exists = plan::chunk_iter_table_exists(config::SQLITE_POOL()).await?;

    if !config::CHECKSUM_CONFIG().resume {
        if table_exists {
            anyhow::bail!(
                "cannot start fresh checksum, chunk_iter table already exists (use --resume to continue)"
            );
        }
        return init_fresh(wp, target_wps).await;
    }

    if table_exists {
        resume_existing(wp, target_wps, tbl_name).await
    } else {
        start_when_iter_missing(wp, target_wps).await
    }
}

/// resume 模式且进度表存在：校验分块模式、统计剩余 chunk。
///
/// 全部跑完且开了 `auto_renew` 就归档旧结果并重新开始下一轮。
async fn resume_existing(
    wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
    tbl_name: &str,
) -> Result<()> {
    // 进度记录的分块模式必须与本次配置一致，否则同一批 boundary 会算出另一批行
    ensure_index_order_matches(tbl_name).await?;

    let resumable: (i64,) = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT COUNT(*) FROM \"{tbl_name}\" WHERE status IN (?, ?)"
    )))
    .bind(plan::ChunkStatus::Doing)
    .bind(plan::ChunkStatus::Pending)
    .fetch_one(config::SQLITE_POOL())
    .await?;

    let total: (i64,) = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT COUNT(*) FROM \"{tbl_name}\""
    )))
    .fetch_one(config::SQLITE_POOL())
    .await?;

    if resumable.0 > 0 {
        info!(
            "resume mode: {} pending/doing chunks out of {} total",
            resumable.0, total.0
        );
        return Ok(());
    }

    // 没活干了
    if config::CHECKSUM_CONFIG().auto_renew {
        info!("resume mode: all chunks done, auto_renew enabled — archiving and restarting");
        archive_and_clear_results(wp, target_wps).await?;
        TableChunkIter::cleanup(config::SQLITE_POOL()).await?;
        init_fresh(wp, target_wps).await
    } else {
        info!(
            "resume mode: all {} chunks completed, nothing to do",
            total.0
        );
        Ok(())
    }
}

/// resume 模式但进度表不存在（例如上一轮正常结束后被 DROP）：按全新开始执行。
///
/// 此时上一轮的结果行可能还留在结果表里：本轮一致的 chunk 根本不写结果表，
/// 残留的旧行会一直留着，被误认为当前轮的不一致。因此：
///   - 开了 `auto_renew`：自动归档并清空（不需要人工介入）
///   - 没开：直接拒绝，要求人工清理
async fn start_when_iter_missing(wp: &db::WrapPool, target_wps: &[&db::WrapPool]) -> Result<()> {
    if config::CHECKSUM_CONFIG().auto_renew {
        let all_pools: Vec<&db::WrapPool> = std::iter::once(wp)
            .chain(target_wps.iter().copied())
            .collect();
        if result_tables_all_empty(&all_pools).await? {
            info!(
                "resume mode: chunk_iter table not found, result tables already empty, starting fresh"
            );
        } else {
            info!(
                "resume mode: chunk_iter table not found, auto_renew enabled — archiving stale results and starting fresh"
            );
            archive_and_clear_results(wp, target_wps).await?;
        }
    } else {
        ensure_result_table_empty(wp, target_wps).await?;
    }
    info!("resume mode: chunk_iter table not found, creating fresh");
    init_fresh(wp, target_wps).await
}

/// 校验进度记录里的分块模式与本次配置一致。
///
/// `force_asc` 和 `native` 切出来的 chunk 不是同一批，同一个 `current_bound`
/// 在两种方向下的含义相反，混用会静默算出错误的边界。
/// 空串表示进度来自没有该列的老版本，模式不可知，一律拒绝续跑。
async fn ensure_index_order_matches(tbl_name: &str) -> Result<()> {
    let current = config::CHECKSUM_CONFIG().index_order;

    let rows: Vec<(String,)> = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT DISTINCT index_order FROM \"{tbl_name}\" WHERE status IN (?, ?)"
    )))
    .bind(plan::ChunkStatus::Doing)
    .bind(plan::ChunkStatus::Pending)
    .fetch_all(config::SQLITE_POOL())
    .await?;

    let orders: Vec<String> = rows.into_iter().map(|(order,)| order).collect();
    check_index_order(&orders, current, tbl_name)
}

/// `ensure_index_order_matches` 的判断部分，抽成纯函数便于单元测试。
fn check_index_order(
    recorded: &[String],
    current: config::IndexOrder,
    tbl_name: &str,
) -> Result<()> {
    if recorded.iter().any(|order| order.is_empty()) {
        anyhow::bail!(
            "进度表 \"{tbl_name}\" 中存在旧版本写入的记录（缺少 index_order），无法判断当时的分块方向。\n请删除该 SQLite 文件并清空结果表后重跑。"
        );
    }

    let current_str = current.to_string();
    if let Some(other) = recorded.iter().find(|order| order.as_str() != current_str) {
        anyhow::bail!(
            "当前 index_order={current_str}，但进度记录是 {other}。\n\
             force_asc 与 native 切出的 chunk 不是同一批，混用会算出错误的 boundary。\n\
             换模式必须先删除 SQLite 进度文件 \"{tbl_name}\"，并清空结果表里这些表的行后重跑。"
        );
    }

    Ok(())
}

/// source + 所有 target 的结果表里是否没有当前 source 写入的行（哨兵、其他 source 的行不算）。
///
/// 用 `LIMIT 1` 探测，不统计行数：这里只关心「有没有残留」。
async fn result_tables_all_empty(pools: &[&db::WrapPool]) -> Result<bool> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    let source = &config::CHECKSUM_CONFIG().source;
    for wp in pools {
        // 部署时写入的哨兵行、共享实例上其他 source 写入的行都不算本 source 的残留
        let has_row: Option<(i64,)> = sqlx::query_as(AssertSqlSafe(format!(
            "SELECT 1 FROM `{}`.`{}` \
             WHERE master_ip = ? AND master_port = ? AND NOT ({SENTINEL_PREDICATE}) LIMIT 1",
            ws.db, ws.result_tbl
        )))
        .bind(&source.host)
        .bind(source.port)
        .fetch_optional(&wp.pool)
        .await?;
        if has_row.is_some() {
            return Ok(false);
        }
    }
    Ok(true)
}

/// resume 时进度表已被删除（例如上一轮正常结束后 DROP），本轮会按全新开始执行。
///
/// 结果表里上一轮的行不会被覆盖掉，因此这里**先全部检查完再一起报**：
/// 否则用户要清一台、跑一次、再撞下一台。
async fn ensure_result_table_empty(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    let mut leftovers: Vec<String> = Vec::new();
    for (role, wp) in instance_roles(source_wp, target_wps) {
        if let Some(line) = instance_leftover(wp, role).await? {
            leftovers.push(line);
        }
    }

    if !leftovers.is_empty() {
        let ws = &config::CHECKSUM_CONFIG().workspace;
        anyhow::bail!(
            "resume 模式：进度表 \"{}\" 不存在（本轮会按全新开始执行），但下面这些实例的结果表 `{}`.`{}` 还留着上一轮的数据：\n{}\n\
             本轮一致的 chunk 不会写结果表，残留旧行会被误认为当前的不一致。\n\
             请在上面这些实例上清空结果表（或换一个 workspace.result_tbl）后重跑。",
            ws.chunk_iter_tbl,
            ws.db,
            ws.result_tbl,
            leftovers.join("\n"),
        );
    }

    Ok(())
}

/// 单个实例的结果表残留描述；没有当前 source 的残留返回 `None`。
async fn instance_leftover(wp: &db::WrapPool, role: InstanceRole) -> Result<Option<String>> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    let source = &config::CHECKSUM_CONFIG().source;

    // 先 LIMIT 1 探一下，命中才做 COUNT(*)，避免每台都全表统计一遍
    // 哨兵行、其他 source 的行不算残留
    let has_row: Option<(i64,)> = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT 1 FROM `{}`.`{}` \
         WHERE master_ip = ? AND master_port = ? AND NOT ({SENTINEL_PREDICATE}) LIMIT 1",
        ws.db, ws.result_tbl
    )))
    .bind(&source.host)
    .bind(source.port)
    .fetch_optional(&wp.pool)
    .await?;
    if has_row.is_none() {
        return Ok(None);
    }

    let (cnt,): (i64,) = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT COUNT(*) FROM `{}`.`{}` \
         WHERE master_ip = ? AND master_port = ? AND NOT ({SENTINEL_PREDICATE})",
        ws.db, ws.result_tbl
    )))
    .bind(&source.host)
    .bind(source.port)
    .fetch_one(&wp.pool)
    .await?;

    Ok(Some(format!(
        "  - {role}: {}:{}（{} / server_id={}），{cnt} 行，上一轮 source: {}:{}",
        wp.host, wp.port, wp.hostname, wp.server_id, source.host, source.port,
    )))
}

/// 全新开始：建进度表并按过滤规则 / 表映射把要校验的表灌进去。
async fn init_fresh(wp: &db::WrapPool, target_wps: &[&db::WrapPool]) -> Result<()> {
    plan::create_chunk_iter_table(config::SQLITE_POOL()).await?;
    if config::TABLE_MAP().is_active() {
        plan::init_chunk_iters_by_table_map(wp, target_wps).await?
    } else {
        let filter = config::Filter::new(&config::CHECKSUM_CONFIG().filter_config)?;
        plan::init_chunk_iters_by_filter(wp, &filter, target_wps).await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::IndexOrder;

    #[test]
    fn matching_mode_passes() {
        check_index_order(
            &["force_asc".to_string()],
            IndexOrder::ForceAsc,
            "chunk_iter",
        )
        .unwrap();
        check_index_order(&["native".to_string()], IndexOrder::Native, "chunk_iter").unwrap();
    }

    #[test]
    fn no_progress_records_passes() {
        // 进度表里没有 pending/doing 的行（例如全部 done），判不出模式也不算冲突
        check_index_order(&[], IndexOrder::Native, "chunk_iter").unwrap();
    }

    #[test]
    fn legacy_empty_record_is_rejected() {
        let err = check_index_order(&[String::new()], IndexOrder::ForceAsc, "chunk_iter")
            .unwrap_err()
            .to_string();
        assert!(err.contains("旧版本"), "应提示进度来自旧版本: {err}");
    }

    #[test]
    fn switched_mode_is_rejected() {
        let err = check_index_order(&["native".to_string()], IndexOrder::ForceAsc, "chunk_iter")
            .unwrap_err()
            .to_string();
        assert!(err.contains("force_asc"), "应给出当前模式: {err}");
        assert!(err.contains("native"), "应给出进度记录的模式: {err}");
    }

    #[test]
    fn mixed_records_are_rejected() {
        // 同一份进度里出现两种模式，只可能是被手工改过
        let err = check_index_order(
            &["force_asc".to_string(), "native".to_string()],
            IndexOrder::ForceAsc,
            "chunk_iter",
        )
        .unwrap_err()
        .to_string();
        assert!(err.contains("native"), "应指出冲突的那个值: {err}");
    }

    // ── InstanceRole ────────────────────────────────────────────

    #[test]
    fn instance_role_display_distinguishes_targets() {
        // 报错里必须能区分 source / lead_target / 第几个 other_target，
        // 只给 host:port 时人工对不上是哪一台
        assert_eq!(InstanceRole::Source.to_string(), "source");
        assert_eq!(InstanceRole::LeadTarget.to_string(), "lead_target");
        assert_eq!(InstanceRole::OtherTarget(1).to_string(), "other_target[1]");
        assert_ne!(
            InstanceRole::OtherTarget(1).to_string(),
            InstanceRole::OtherTarget(2).to_string()
        );
    }
}
