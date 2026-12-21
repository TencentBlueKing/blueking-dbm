//! 结果归档、清理，以及「校验被禁用」路径。

use crate::checksum::result::{MARKER_DB_TBL, SENTINEL_PREDICATE, write_marker_into};
use crate::{config, db};
use anyhow::Result;
use sqlx::AssertSqlSafe;
use tracing::{error, info};

/// 历史表保留天数：归档表只保留最近这么多天，更早的在写入前淘汰。
const HISTORY_KEEP_DAYS: u32 = 14;

/// 分批删除的批大小。
///
/// 一条 `DELETE` 删全表会变成大事务：长时间持锁、undo 膨胀、被复制/中间件放大。
/// 按批删可以在批次之间释放资源，单批也更容易走完。
const PURGE_BATCH: u64 = 1000;

/// 校验被禁用（`enable: false`）时的行为，对齐旧版 Go 实现：
///   - 不跑校验、不建 workspace、不动结果表与 SQLite 进度表
///   - 只往 source + 所有 target 的 `*_history` 写一行标记记录
///
/// 标记行直接写 `*_history`：禁用路径没有归档步骤，写进结果表就永远进不了 history。
/// 每个实例都写：消费端（DBHA / verify）读的是从库，而 rs 的连接都关了 binlog。
pub(super) async fn run_disabled(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    let history_tbl = format!("{}_history", ws.result_tbl);
    info!(
        "checksum disabled (enable=false): skip checksum, only write marker `{MARKER_DB_TBL}` to `{}`.`{history_tbl}`",
        ws.db
    );
    for wp in std::iter::once(source_wp).chain(target_wps.iter().copied()) {
        write_history_marker(wp, &ws.db, &history_tbl).await?;
    }
    Ok(())
}

/// 在一个实例的 `*_history` 里写入标记记录（表不存在时先建表）。
async fn write_history_marker(wp: &db::WrapPool, db_name: &str, history_tbl: &str) -> Result<()> {
    ensure_history_table(wp, db_name, history_tbl).await?;
    write_marker_into(&wp.pool, history_tbl)
        .await
        .inspect(|_| {
            info!(
                "marker `{MARKER_DB_TBL}` written to `{db_name}`.`{history_tbl}` on {}:{}",
                wp.host, wp.port
            )
        })
        .inspect_err(|e| {
            error!(
                "write marker `{MARKER_DB_TBL}` to `{db_name}`.`{history_tbl}` on {}:{} failed: {e}",
                wp.host, wp.port
            )
        })?;
    Ok(())
}

/// 历史表 DDL（`*_history`）。
///
/// 索引：
///   PRIMARY KEY (master_ip,master_port,db,tbl,chunk,ts) —— 归档行的唯一性
///   ts_db_tbl (ts,db,tbl)  —— 淘汰过期数据（WHERE ts < ...）走最左前缀 ts
///   db_tbl_ts (db,tbl,ts)  —— 按表翻历史（WHERE db=? AND tbl=? ORDER BY ts）
fn history_table_ddl(db_name: &str, history_tbl: &str) -> String {
    format!(
        "CREATE TABLE IF NOT EXISTS `{db_name}`.`{history_tbl}` (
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
  `ts` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `reported` int DEFAULT '1',
  PRIMARY KEY (`master_ip`,`master_port`,`db`,`tbl`,`chunk`,`ts`),
  KEY `ts_db_tbl` (`ts`,`db`,`tbl`),
  KEY `db_tbl_ts` (`db`,`tbl`,`ts`)
) ENGINE=InnoDB"
    )
}

/// 确保实例上存在 `db.history_tbl`（部署时 dbactuator 已建，这里是兜底）。
async fn ensure_history_table(wp: &db::WrapPool, db_name: &str, history_tbl: &str) -> Result<()> {
    wp.exec_ddl_with_binlog(&history_table_ddl(db_name, history_tbl))
        .await
        .inspect(|_| {
            info!(
                "history table `{db_name}`.`{history_tbl}` ready on {}:{}",
                wp.host, wp.port
            )
        })
        .inspect_err(|e| {
            error!(
                "create history table `{db_name}`.`{history_tbl}` on {}:{} failed: {e}",
                wp.host, wp.port
            )
        })?;
    Ok(())
}

/// 将结果表数据归档到 history 表，然后清空结果表（source + 所有 target 各执行一遍）。
pub(super) async fn archive_and_clear_results(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    let history_tbl = format!("{}_history", ws.result_tbl);

    let all_pools: Vec<&db::WrapPool> = std::iter::once(source_wp)
        .chain(target_wps.iter().copied())
        .collect();
    for wp in &all_pools {
        archive_one_instance(wp, &ws.db, &ws.result_tbl, &history_tbl).await?;
    }
    Ok(())
}

/// 单实例：建 history 表 → 淘汰过期归档 → 转存 → 清空结果表。
async fn archive_one_instance(
    wp: &db::WrapPool,
    db_name: &str,
    result_tbl: &str,
    history_tbl: &str,
) -> Result<()> {
    ensure_history_table(wp, db_name, history_tbl).await?;

    // 先淘汰再写入：归档表按 ts 只保留 HISTORY_KEEP_DAYS 天
    let purged = purge_expired_history(wp, db_name, history_tbl).await?;
    if purged > 0 {
        info!(
            "purged {purged} rows older than {HISTORY_KEEP_DAYS}d from `{history_tbl}` on {}:{}",
            wp.host, wp.port
        );
    }

    // INSERT IGNORE：清空结果表是分批 DELETE，中途失败会留下部分行，而历史表里
    // 已经有这些行的归档（主键含 ts）。下次启动重新归档时，重复行按主键跳过，
    // 避免 1062 把启动直接卡死。
    //
    // 只归档本 source 写入的行：共享实例（如 repeater 同时是其他 master 的 target）
    // 结果表里可能有其他 master_ip/master_port 的行，不能一起转存/清掉。
    // 部署写入的哨兵行不归档：它是假成功占位，不能进 `*_history`。
    // 正常成功轮次里哨兵在写 marker 时已删除，这里过滤是兜底。
    // 历史表比结果表多 `reported` 列（默认 1），所以 INSERT 必须指定目标列名，
    // 结果表这边直接 SELECT * 取全部 14 列。
    let insert_sql = format!(
        "INSERT IGNORE INTO `{db_name}`.`{history_tbl}` ( \
           `master_ip`, `master_port`, `db`, `tbl`, `chunk`, `chunk_time`, `chunk_index`, \
           `lower_boundary`, `upper_boundary`, `this_crc`, `this_cnt`, `master_crc`, `master_cnt`, `ts` \
         ) SELECT * FROM `{db_name}`.`{result_tbl}` \
         WHERE master_ip = ? AND master_port = ? AND NOT ({SENTINEL_PREDICATE})"
    );
    let source = &config::CHECKSUM_CONFIG().source;
    sqlx::query(AssertSqlSafe(insert_sql))
        .bind(&source.host)
        .bind(source.port)
        .execute(&wp.pool)
        .await
        .inspect(|r| {
            info!(
                "archived {} rows to history on {}:{}",
                r.rows_affected(),
                wp.host,
                wp.port
            )
        })
        .inspect_err(|e| error!("archive to history on {}:{} failed: {e}", wp.host, wp.port))?;

    // 不用 TRUNCATE：部分版本 / 中间件上它的行为不一致（隐式提交、表锁、DDL 语义）。
    // 改成分批 DELETE，逐批释放锁。
    let cleared = clear_result_table(wp, db_name, result_tbl).await?;
    info!(
        "cleared {cleared} rows from result table on {}:{}",
        wp.host, wp.port
    );
    Ok(())
}

/// 分批删除归档表里超过 [`HISTORY_KEEP_DAYS`] 天的行，返回删除总行数。
///
/// `ts` 是 TIMESTAMP，session 时区在连接建立时统一设为 UTC，
/// 因此 `NOW()` 与写入时的 `CURRENT_TIMESTAMP` 语义一致。
async fn purge_expired_history(wp: &db::WrapPool, db_name: &str, history_tbl: &str) -> Result<u64> {
    let sql = format!(
        "DELETE FROM `{db_name}`.`{history_tbl}` \
         WHERE ts < NOW() - INTERVAL {HISTORY_KEEP_DAYS} DAY LIMIT {PURGE_BATCH}"
    );

    let mut total = 0u64;
    loop {
        let affected = sqlx::query(AssertSqlSafe(sql.clone()))
            .execute(&wp.pool)
            .await
            .map_err(|e| {
                anyhow::anyhow!(
                    "purge expired history on {}:{} failed: {e}",
                    wp.host,
                    wp.port
                )
            })?
            .rows_affected();
        total += affected;
        if affected < PURGE_BATCH {
            return Ok(total);
        }
    }
}

/// 分批清空结果表（替代 `TRUNCATE`），返回删除总行数。
///
/// 只删除当前 source 写入的行（`master_ip/master_port` 匹配），保留同结果表里
/// 其他 source 的行；哨兵行由 [`crate::checksum::result::delete_sentinel`] 单独处理。
async fn clear_result_table(wp: &db::WrapPool, db_name: &str, result_tbl: &str) -> Result<u64> {
    let sql = format!(
        "DELETE FROM `{db_name}`.`{result_tbl}` \
         WHERE master_ip = ? AND master_port = ? LIMIT {PURGE_BATCH}"
    );
    let source = &config::CHECKSUM_CONFIG().source;

    let mut total = 0u64;
    loop {
        let affected = sqlx::query(AssertSqlSafe(sql.clone()))
            .bind(&source.host)
            .bind(source.port)
            .execute(&wp.pool)
            .await
            .map_err(|e| {
                anyhow::anyhow!("clear result table on {}:{} failed: {e}", wp.host, wp.port)
            })?
            .rows_affected();
        total += affected;
        if affected < PURGE_BATCH {
            return Ok(total);
        }
    }
}
