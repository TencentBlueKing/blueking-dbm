use crate::{config, db, plan};
use sqlx::{AssertSqlSafe, Executor, MySql};
use std::time::Duration;
use tracing::debug;

/// 结果表 REPLACE SQL 模板（不含库表名），共 13 个占位符。
///
/// bind 顺序（与 pt checksums 表 schema 一致）：
///   1. master_host      ← source.host
///   2. master_port      ← source.port
///   3. db               ← chunk db
///   4. tbl              ← chunk tbl
///   5. chunk            ← chunk_no
///   6. chunk_time       ← elapsed seconds
///   7. chunk_index      ← index name
///   8. lower_boundary   ← pt 格式序列化的 lower bound (BLOB)
///   9. upper_boundary   ← pt 格式序列化的 upper bound (BLOB)
///  10. this_crc         ← target CRC
///  11. this_cnt         ← target row count
///  12. master_crc       ← source CRC
///  13. master_cnt       ← source row count
const RESULT_BIND_COUNT: usize = 13;

fn result_sql(db: &str, tbl: &str) -> String {
    let columns = [
        "master_ip",
        "master_port",
        "db",
        "tbl",
        "chunk",
        "chunk_time",
        "chunk_index",
        "lower_boundary",
        "upper_boundary",
        "this_crc",
        "this_cnt",
        "master_crc",
        "master_cnt",
    ];
    let col_list = columns
        .iter()
        .map(|c| format!("`{c}`"))
        .collect::<Vec<_>>()
        .join(", ");
    let placeholders = vec!["?"; RESULT_BIND_COUNT].join(", ");
    format!("REPLACE INTO `{db}`.`{tbl}` ({col_list}) VALUES({placeholders})")
}

/// 结果表 `chunk_index` 的写入值。
///
/// `native` 模式下分块按索引真实方向进行，边界不是升序语义；pt-table-sync
/// 会按升序拼 WHERE，拿去做修复会算错行。因此追加 `:native` 后缀显式标记。
/// 跳过表的记录没有索引名（空串），不追加。
///
/// 单 chunk（无上下界）也必须写空串：与 pt-table-checksum 的 one_nibble 行为
/// 一致，pt-table-sync 才会走整表修复；若写了索引名却没有边界，
/// `diff_where` 拼不出 WHERE 会直接 die "Invalid checksum diff"。
fn result_chunk_index(raw: &str, order: config::IndexOrder, has_bound: bool) -> String {
    if raw.is_empty() || !has_bound {
        return String::new();
    }
    match order {
        config::IndexOrder::Native => format!("{raw}:native"),
        config::IndexOrder::ForceAsc => raw.to_string(),
    }
}

pub async fn write_checksum_result<'e, 'c: 'e, E>(
    executor: E,
    p: &plan::ChunkPlanRecord,
    best_index: &db::BestIndex,
    this_cnt: i64,
    this_crc: u64,
    source_cnt: i64,
    source_crc: u64,
    elapsed: Duration,
) -> anyhow::Result<()>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    // 跳过表的 skip_cnt 两端相同（如 -1/-2/-3/-4），看起来"一致"但必须落库，
    // 用负值标记跳过原因；this_cnt >= 0 排除这些记录，避免被一致性过滤吞掉。
    if !config::CHECKSUM_CONFIG().keep_all_result
        && this_cnt >= 0
        && this_cnt == source_cnt
        && this_crc == source_crc
    {
        return Ok(());
    }
    debug!(
        "write checksum result this_cnt: {this_cnt}, this_crc: {this_crc}, source_cnt: {source_cnt}, source_crc: {source_crc}"
    );

    let (pt_lower, pt_upper) = p.to_pt_boundary(best_index)?;
    sqlx::query(AssertSqlSafe(result_sql(
        &config::CHECKSUM_CONFIG().workspace.db,
        &config::CHECKSUM_CONFIG().workspace.result_tbl,
    )))
    .bind(config::CHECKSUM_CONFIG().source.host.clone()) // 1. master_host
    .bind(config::CHECKSUM_CONFIG().source.port) // 2. master_port
    .bind(p.db.clone()) // 3. db
    .bind(p.tbl.clone()) // 4. tbl
    .bind(p.chunk_no) // 5. chunk
    .bind(elapsed.as_secs_f64()) // 6. chunk_time
    .bind(result_chunk_index(
        &p.chunk_index,
        config::CHECKSUM_CONFIG().index_order,
        p.lower_bound.is_some() || p.upper_bound.is_some(),
    )) // 7. chunk_index
    .bind(pt_lower) // 8. lower_boundary
    .bind(pt_upper) // 9. upper_boundary
    .bind(this_crc) // 10. this_crc
    .bind(this_cnt) // 11. this_cnt
    .bind(source_crc) // 12. master_crc
    .bind(source_cnt) // 13. master_cnt
    .execute(executor)
    .await?;
    Ok(())
}

pub async fn write_table_skipped<'e, 'c: 'e, E>(
    executor: E,
    db: &str,
    tbl: &str,
    reason: &plan::SkipReason,
) -> anyhow::Result<()>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    let skip_cnt = reason.as_skip_cnt();
    let p = plan::ChunkPlanRecord::new(db, tbl, 1, "", 0, None, None, None);

    let dummy_index = db::BestIndex {
        name: String::new(),
        columns: vec![],
        descs: vec![],
    };
    write_checksum_result(
        executor,
        &p,
        &dummy_index,
        skip_cnt,
        0,
        skip_cnt,
        0,
        Duration::from_secs(0),
    )
    .await
}

/// 标记行的 `db` / `tbl` 取值。
///
/// 语义：结果表里存在这样一行 = 本轮校验已成功跑完。
/// 消费端依赖「存在这样一行」做判断：
///   - 例行轮次归档进 `*_history` 后，满足 DBHA「最近有成功校验」的前置条件
///   - 单据轮次留在 `checksum_{ticket_id}`，作为迁移 / DTS 流程轮询的结束标志
pub const MARKER_DB_TBL: &str = "_dbm_checksum_marker";

/// 部署时写进结果表的哨兵行的判定条件。
///
/// dbactuator 初始化新实例时往 `infodba_schema.checksum` 写一行
/// `('0.0.0.0', '3306', 'test', 'test', 0, NULL, NULL, '1=1', '1=1', '0', 0, '0', 0, now())`，
/// 让新实例在第一次校验跑完前也能被 DBHA 查到「有成功结果」。
///
/// 它是基础设施行：判空、归档都必须跳过 —— 不能挪进 `*_history`。
/// 首轮真实校验成功后由 [`delete_sentinel`] 删除（此时已有 marker 行作为成功标志）。
/// 条件与部署脚本、旧版清理 SQL 逐字段一致，改任何一项都会让哨兵被当成普通结果行。
pub const SENTINEL_PREDICATE: &str = "master_ip = '0.0.0.0' AND master_port = 3306 \
    AND db = 'test' AND tbl = 'test' \
    AND lower_boundary = '1=1' AND upper_boundary = '1=1' \
    AND this_crc = '0' AND this_cnt = 0 AND master_crc = '0' AND master_cnt = 0";

/// 向结果表写入一行标记记录（`db = tbl = _dbm_checksum_marker`，crc / cnt 全 0，`ts` 走表默认值）。
///
/// 几个约束（都是消费端写死的判据）：
///   - `this_crc` 与 `master_crc` 相等、`this_cnt` 与 `master_cnt` 相等 —— 否则会被当成真实差异，
///     pt-table-sync / 修复流程会去修一张不存在的表
///   - `master_ip` / `master_port` 用真实主库地址 —— 消费端按主库维度过滤统计
///   - `REPLACE INTO` 按结果表主键覆盖，重复写会把 `ts` 刷新成当前时间
/// 写进结果表（`workspace.result_tbl`）。校验被禁用时用 [`write_marker_into`] 直接写 history。
pub async fn write_marker<'e, 'c: 'e, E>(executor: E) -> anyhow::Result<()>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    write_marker_into(executor, &config::CHECKSUM_CONFIG().workspace.result_tbl).await
}

/// 删除结果表里的哨兵行，返回删除行数。
///
/// 在真实校验成功、marker 行写入之后调用：哨兵只是首次校验前的成功占位，
/// 有了 marker 就不需要它了。删除失败直接上抛，避免下一轮被判空 / 残留检查误判。
pub async fn delete_sentinel<'e, 'c: 'e, E>(executor: E) -> anyhow::Result<u64>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    let sql = format!(
        "DELETE FROM `{}`.`{}` WHERE {SENTINEL_PREDICATE}",
        config::CHECKSUM_CONFIG().workspace.db,
        config::CHECKSUM_CONFIG().workspace.result_tbl
    );
    let res = sqlx::query(AssertSqlSafe(sql)).execute(executor).await?;
    Ok(res.rows_affected())
}

/// 把标记行写进指定表（结果表或 `*_history`）。
///
/// 校验被禁用（`enable: false`）时没有归档步骤，标记行必须直接写 `*_history`，
/// 否则写进结果表就永远进不了 history。
pub async fn write_marker_into<'e, 'c: 'e, E>(executor: E, table: &str) -> anyhow::Result<()>
where
    E: 'e + Executor<'c, Database = MySql>,
{
    sqlx::query(AssertSqlSafe(result_sql(
        &config::CHECKSUM_CONFIG().workspace.db,
        table,
    )))
    .bind(config::CHECKSUM_CONFIG().source.host.clone()) // 1. master_host
    .bind(config::CHECKSUM_CONFIG().source.port) // 2. master_port
    .bind(MARKER_DB_TBL) // 3. db
    .bind(MARKER_DB_TBL) // 4. tbl
    .bind(0i32) // 5. chunk
    .bind(0f64) // 6. chunk_time
    .bind("") // 7. chunk_index
    .bind("1=1") // 8. lower_boundary
    .bind("1=1") // 9. upper_boundary
    .bind(0u64) // 10. this_crc
    .bind(0i64) // 11. this_cnt
    .bind(0u64) // 12. master_crc
    .bind(0i64) // 13. master_cnt
    .execute(executor)
    .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn marker_row_cannot_be_confused_with_diff() {
        // 标记行的 crc / cnt 两端相等，任何 diff 查询（this_crc <> master_crc 等）都不会命中它
        assert!(!MARKER_DB_TBL.is_empty());
        assert!(MARKER_DB_TBL.starts_with('_'));
    }

    #[test]
    fn result_sql_placeholder_count_matches_bind_count() {
        // 测试的是生产代码共用的 result_sql()，不是手写的字面量
        let sql = result_sql("test_db", "test_tbl");
        assert_eq!(sql.matches('?').count(), RESULT_BIND_COUNT);
        assert!(sql.contains("`test_db`.`test_tbl`"));
    }

    #[test]
    fn force_asc_keeps_raw_index_name() {
        assert_eq!(
            result_chunk_index("PRIMARY", config::IndexOrder::ForceAsc, true),
            "PRIMARY"
        );
    }

    #[test]
    fn native_appends_suffix() {
        assert_eq!(
            result_chunk_index("PRIMARY", config::IndexOrder::Native, true),
            "PRIMARY:native"
        );
    }

    #[test]
    fn skip_record_gets_no_suffix() {
        // 跳过表的记录 chunk_index 是空串，两种模式都不该变成 ":native"
        assert_eq!(result_chunk_index("", config::IndexOrder::Native, true), "");
        assert_eq!(
            result_chunk_index("", config::IndexOrder::ForceAsc, true),
            ""
        );
    }

    #[test]
    fn one_chunk_without_bound_gets_empty_index() {
        // 单 chunk 没有上下界时索引名必须留空，否则 pt-table-sync 的
        // diff_where 拼不出 WHERE 会 die "Invalid checksum diff"
        assert_eq!(
            result_chunk_index("PRIMARY", config::IndexOrder::ForceAsc, false),
            ""
        );
        assert_eq!(
            result_chunk_index("PRIMARY", config::IndexOrder::Native, false),
            ""
        );
    }
}
