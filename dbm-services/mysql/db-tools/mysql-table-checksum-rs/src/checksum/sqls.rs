use crate::{config, db};

/// 生成 CONCAT_WS 的参数列表，nullable 列非空时追加 ISNULL bitmap。
///
/// 例如 columns = [a, b, c]，nullable = [b, c]：
///   `a`, `b`, `c`, CONCAT(ISNULL(`b`), ISNULL(`c`))
fn concat_ws_expr(table_column_names: &[String], nullable_column_names: &[String]) -> String {
    let cols = table_column_names
        .iter()
        .map(|x| format!("CAST(`{x}` AS BINARY)"))
        .collect::<Vec<String>>()
        .join(", ");

    if nullable_column_names.is_empty() {
        cols
    } else {
        let bitmap = format!(
            "CONCAT({})",
            nullable_column_names
                .iter()
                .map(|x| format!("ISNULL(`{x}`)"))
                .collect::<Vec<String>>()
                .join(", ")
        );
        format!("{cols}, {bitmap}")
    }
}

/// 生成 checksum 的 SELECT 表达式（不含 FROM）。
///
/// ```sql
/// SELECT COUNT(*) AS cnt, CAST(BIT_XOR(CAST(CRC32(CONCAT_WS('#', ...)) AS UNSIGNED)) AS UNSIGNED) AS crc
/// ```
///
/// 与 pt-table-checksum 的差异（有意为之）：
/// - pt 默认用 `LOWER(CONV(BIT_XOR(...),10,16))`（16 进制字符串），本工具用整数。
/// - pt 对 char/blob/json 列包 `CONVERT(... USING utf8mb4)` 和列级 `CRC32()`。
///   两端结果不互通：同一张 checksums 表的 this_crc / master_crc 都由本工具计算，
///   表示形式不同不影响差异检测；但不能与 pt 混跑后直接对比 crc 值。
///
/// 关于 crc 的 `CAST(... AS UNSIGNED)`：
/// 调用方用 `(i64, u64)` 解码该结果集，而 sqlx 的 u64 只接受带 UNSIGNED 标志的列
/// （signed BIGINT 只能解码为 i64）。`BIT_XOR()` 本身是 unsigned，但
/// `COALESCE(<unsigned>, 0)`（以及字面量 `0`）的 unsigned 标志会被丢掉，
/// 实测在 MySQL 5.7 上 `COALESCE(BIT_XOR(...), 0)` 的元数据是 signed LONGLONG，
/// 直接解码 u64 会报 mismatched types。故在最外层显式 CAST 成 UNSIGNED。
/// 值域上 BIT_XOR 的输入是 u32 的 CRC32，CAST 不改变取值。
fn checksum_select_expr(table_column_names: &[String], nullable_column_names: &[String]) -> String {
    if config::CHECKSUM_CONFIG().with_crc {
        format!(
            "SELECT COUNT(*) AS cnt, CAST(COALESCE(BIT_XOR(CAST(CRC32(CONCAT_WS('#', {})) AS UNSIGNED)), 0) AS UNSIGNED) AS crc",
            concat_ws_expr(table_column_names, nullable_column_names)
        )
    } else {
        "SELECT COUNT(*) AS cnt, CAST(0 AS UNSIGNED) AS crc".to_string()
    }
}

/// 直接从表读取的 checksum SQL。
///
/// ```sql
/// SELECT ... FROM `db`.`tbl` FORCE INDEX(`idx`)
/// ```
pub fn base_checksum_sql(
    db: &str,
    tbl: &str,
    index_name: &str,
    table_column_names: &[String],
    nullable_column_names: &[String],
) -> String {
    format!(
        "{} FROM `{}`.`{}` FORCE INDEX(`{}`)",
        checksum_select_expr(table_column_names, nullable_column_names),
        db,
        tbl,
        index_name
    )
}

/// 从子查询读取的 checksum SQL（用于 re_split 分页）。
///
/// ```sql
/// SELECT ... FROM (subquery) t
/// ```
pub fn subquery_checksum_sql(
    subquery: &str,
    table_column_names: &[String],
    nullable_column_names: &[String],
) -> String {
    format!(
        "{} FROM ({}) t",
        checksum_select_expr(table_column_names, nullable_column_names),
        subquery
    )
}

/// 为 nibble chunk 拼接 WHERE 子句（lower + upper bound）。
///
/// 调用 `BestIndex::generate_cmp_where` 生成 pt 兼容的三角展开 WHERE 模板，
/// nullable 列保留 `?` 占位符（bind 2 次），由 MySQL 在运行时求值。
/// 返回 (带 WHERE 的完整 SQL, 需要 bind 的值列表，含 NULL)。
pub fn nibble_where_clause(
    sql: String,
    best_index: &db::BestIndex,
    lower_values: Option<&[db::MappedValueType]>,
    upper_values: Option<&[db::MappedValueType]>,
) -> (String, Vec<db::MappedValueType>) {
    nibble_where_clause_ex(sql, best_index, lower_values, upper_values, false)
}

/// 与 `nibble_where_clause` 相同，但 `lower_exclusive=true` 时 lower bound 用 `>` 代替 `>=`。
/// 用于 re_split 子段避免 boundary 行被相邻段重复计算。
pub fn nibble_where_clause_ex(
    sql: String,
    best_index: &db::BestIndex,
    lower_values: Option<&[db::MappedValueType]>,
    upper_values: Option<&[db::MappedValueType]>,
    lower_exclusive: bool,
) -> (String, Vec<db::MappedValueType>) {
    let mut parts = vec![];
    let mut all_binds = vec![];

    if let Some(lower) = lower_values {
        let (clause, binds) = if lower_exclusive {
            best_index.nibble_where_lower_clause_exclusive(lower)
        } else {
            best_index.nibble_where_lower_clause(lower)
        };
        parts.push(clause);
        all_binds.extend(binds);
    }
    if let Some(upper) = upper_values {
        let (clause, binds) = best_index.nibble_where_upper_clause(upper);
        parts.push(clause);
        all_binds.extend(binds);
    }

    (append_where_parts(sql, &parts), all_binds)
}

fn append_where_parts(mut sql: String, parts: &[String]) -> String {
    if parts.is_empty() {
        return sql;
    }

    sql += format!(
        " WHERE {}",
        parts
            .iter()
            .map(|x| format!("({x})"))
            .collect::<Vec<String>>()
            .join(" AND ")
    )
    .as_str();

    sql
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::db::{BestIndex, ColumnInfo, MappedValueType};
    use sqlparser::ast::DataType;

    fn col(name: &str, nullable: bool) -> ColumnInfo {
        ColumnInfo {
            name: name.to_string(),
            nullable,
            data_type: DataType::Int(None),
            is_inc: false,
        }
    }

    fn idx(name: &str, columns: Vec<ColumnInfo>) -> BestIndex {
        let descs = vec![false; columns.len()];
        BestIndex {
            name: name.to_string(),
            columns,
            descs,
        }
    }

    // ── concat_ws_expr ──────────────────────────────────────────

    #[test]
    fn concat_ws_no_nullable() {
        let cols = vec!["a".into(), "b".into()];
        let result = concat_ws_expr(&cols, &[]);
        assert_eq!(result, "CAST(`a` AS BINARY), CAST(`b` AS BINARY)");
    }

    #[test]
    fn concat_ws_with_nullable() {
        let cols = vec!["a".into(), "b".into(), "c".into()];
        let nullable = vec!["b".into(), "c".into()];
        let result = concat_ws_expr(&cols, &nullable);
        assert_eq!(
            result,
            "CAST(`a` AS BINARY), CAST(`b` AS BINARY), CAST(`c` AS BINARY), CONCAT(ISNULL(`b`), ISNULL(`c`))"
        );
    }

    #[test]
    fn concat_ws_single_nullable() {
        let cols = vec!["id".into(), "name".into()];
        let nullable = vec!["name".into()];
        let result = concat_ws_expr(&cols, &nullable);
        assert_eq!(
            result,
            "CAST(`id` AS BINARY), CAST(`name` AS BINARY), CONCAT(ISNULL(`name`))"
        );
    }

    // ── append_where_parts ──────────────────────────────────────

    #[test]
    fn append_where_empty_parts() {
        let sql = "SELECT 1 FROM t".to_string();
        assert_eq!(append_where_parts(sql.clone(), &[]), sql);
    }

    #[test]
    fn append_where_single_part() {
        let sql = "SELECT 1 FROM t".to_string();
        let result = append_where_parts(sql, &["`id` >= ?".into()]);
        assert_eq!(result, "SELECT 1 FROM t WHERE (`id` >= ?)");
    }

    #[test]
    fn append_where_two_parts() {
        let sql = "SELECT 1 FROM t".to_string();
        let result = append_where_parts(sql, &["`id` >= ?".into(), "`id` <= ?".into()]);
        assert_eq!(result, "SELECT 1 FROM t WHERE (`id` >= ?) AND (`id` <= ?)");
    }

    // ── nibble_where_clause ───────────────────────────

    #[test]
    fn nibble_where_lower_only() {
        let bi = idx("PRIMARY", vec![col("id", false)]);
        let lower = vec![MappedValueType::I64(10)];
        let (sql, binds) = nibble_where_clause("SELECT 1 FROM t".into(), &bi, Some(&lower), None);
        assert!(sql.contains("WHERE"));
        assert!(sql.contains(">="));
        assert_eq!(binds.len(), 1);
    }

    #[test]
    fn nibble_where_both_bounds() {
        let bi = idx("PRIMARY", vec![col("id", false)]);
        let lower = vec![MappedValueType::I64(10)];
        let upper = vec![MappedValueType::I64(20)];
        let (sql, binds) =
            nibble_where_clause("SELECT 1 FROM t".into(), &bi, Some(&lower), Some(&upper));
        assert!(sql.contains("AND"));
        assert_eq!(binds.len(), 2);
    }

    #[test]
    fn nibble_where_no_bounds() {
        let bi = idx("PRIMARY", vec![col("id", false)]);
        let (sql, binds) = nibble_where_clause("SELECT 1 FROM t".into(), &bi, None, None);
        assert!(!sql.contains("WHERE"));
        assert!(binds.is_empty());
    }

    #[test]
    fn nibble_where_nullable_col_binds_count() {
        // nullable 列：lower 产生 2 bind，upper 产生 2 bind
        let bi = idx("uk", vec![col("id", true)]);
        let lower = vec![MappedValueType::I64(10)];
        let upper = vec![MappedValueType::I64(20)];
        let (_, binds) =
            nibble_where_clause("SELECT 1 FROM t".into(), &bi, Some(&lower), Some(&upper));
        assert_eq!(binds.len(), 4);
    }
}
