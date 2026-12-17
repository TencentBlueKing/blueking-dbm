use crate::db::meta::{ColumnInfo, index_column_info, table_column_infos_from};
use crate::db::value::SupportedDataType;
use sqlparser::ast::{
    CreateTable, DataType, IndexColumn, OrderBySort, PrimaryKeyConstraint, UniqueConstraint,
};

#[derive(Debug, Clone)]
pub struct BestIndex {
    pub name: String,
    pub columns: Vec<ColumnInfo>,
    /// 索引每列的排序方向，`true` = DESC；长度与 `columns` 一致。
    ///
    /// 必须保留方向：`ORDER BY` 要与索引物理顺序一致才能避免 filesort，
    /// 且 DESC 列的范围比较符与 ASC 相反。
    pub descs: Vec<bool>,
}

/// 索引列是否声明显式为 `DESC`（未写 = ASC）。
fn is_desc(c: &IndexColumn) -> bool {
    matches!(c.column.options.sort, Some(OrderBySort::Desc))
}

/// 该列能否用于分块：类型可支持、非 ENUM、非可空。
///
/// 选索引（`select_best_index`）和 resume 重建索引（`rebuild_checksum_index`）
/// 两条路径都必须过这一关：ENUM 的排序语义和可空列的 NULL 位置都会让 chunk
/// 边界与预期不符。规则只在这里定义一次，避免两处判断给出不同答案。
pub fn is_chunkable_column(info: &ColumnInfo) -> bool {
    SupportedDataType::try_from(info.data_type.clone()).is_ok()
        && !matches!(info.data_type, DataType::Enum(_, _))
        && !info.nullable
}

/// 校验索引的每一列都能用于分块，失败时指出具体是哪一列。
fn ensure_chunkable_columns(columns: &[ColumnInfo]) -> anyhow::Result<()> {
    for c in columns {
        if !is_chunkable_column(c) {
            anyhow::bail!(
                "column `{}` ({:?}, nullable={}) cannot be used for chunking",
                c.name,
                c.data_type,
                c.nullable
            );
        }
    }
    Ok(())
}

/// 索引列方向带来的排序代价，返回 `(是否必须 filesort, 是否反向扫描)`。
///
/// `force_asc` 下 `ORDER BY` 会被强制成升序：
/// - 全 ASC 索引可以正向扫描，`(0, 0)`；
/// - 全 DESC 索引反向扫描时每列方向一起翻转，等价于升序，`(0, 1)`；
/// - 混合方向正向/反向都不满足升序，只能 filesort，`(1, 0)`。
///
/// 反向扫描没有 filesort，但读 B-tree 页的方向反了，缓存不友好，
/// 所以只在前面的条件全相等时用 `1` 这个值做破平局。
pub fn direction_cost(descs: &[bool]) -> (u8, u8) {
    let desc_count = descs.iter().filter(|desc| **desc).count();
    if desc_count == 0 {
        (0, 0)
    } else if desc_count == descs.len() {
        (0, 1)
    } else {
        (1, 0)
    }
}

/// 翻转比较符（DESC 索引列的物理顺序与值升序相反）。
fn flip_cmp(op: &str) -> &str {
    match op {
        ">=" => "<=",
        "<=" => ">=",
        ">" => "<",
        "<" => ">",
        other => other,
    }
}

impl BestIndex {
    pub fn from_pk(ct: &CreateTable, pk: &PrimaryKeyConstraint) -> anyhow::Result<Self> {
        let column_infos = table_column_infos_from(ct);
        let columns = pk
            .columns
            .iter()
            .map(|c| Ok(index_column_info(c, &column_infos)?.clone()))
            .collect::<anyhow::Result<Vec<ColumnInfo>>>()?;
        ensure_chunkable_columns(&columns)?;
        Ok(Self {
            name: "PRIMARY".to_string(),
            columns,
            descs: pk.columns.iter().map(is_desc).collect(),
        })
    }
    pub fn from_uc(ct: &CreateTable, uc: &UniqueConstraint) -> anyhow::Result<Self> {
        let column_infos = table_column_infos_from(ct);
        let columns = uc
            .columns
            .iter()
            .map(|c| Ok(index_column_info(c, &column_infos)?.clone()))
            .collect::<anyhow::Result<Vec<ColumnInfo>>>()?;
        ensure_chunkable_columns(&columns)?;
        Ok(Self {
            name: uc.index_name.as_ref().unwrap().value.clone(),
            columns,
            descs: uc.columns.iter().map(is_desc).collect(),
        })
    }
    /// 强制按升序使用该索引：清空所有方向标记。
    ///
    /// 对应 `index_order = force_asc`：边界按值升序生成，产物与
    /// pt-table-checksum 一致。索引本身照常使用，但含降序列时
    /// `ORDER BY` 与索引物理顺序不符，边界查询会退化为 filesort。
    pub fn force_asc(&mut self) {
        self.descs = vec![false; self.columns.len()];
    }

    pub fn quoted_columns_str(&self, sep: &str) -> String {
        self.columns
            .iter()
            .map(|c| match c.data_type {
                DataType::Date
                | DataType::Time(_, _)
                | DataType::Datetime(_)
                | DataType::Timestamp(_, _) => format!("CAST(`{}` AS CHAR)", c.name),
                _ => format!("`{}`", c.name),
            })
            .collect::<Vec<String>>()
            .join(sep)
    }

    /// ORDER BY 专用：直接用列名，与索引物理顺序一致。
    ///
    /// enum 列不再出现在 BestIndex 中（best_index.rs 已排除含 enum 列的 UK），
    /// 因此无需 CONCAT 强制字符串排序。
    pub fn order_by_str(&self, sep: &str) -> String {
        self.columns
            .iter()
            .enumerate()
            .map(|(i, c)| {
                if self.descs.get(i).copied().unwrap_or(false) {
                    format!("`{}` DESC", c.name)
                } else {
                    format!("`{}`", c.name)
                }
            })
            .collect::<Vec<String>>()
            .join(sep)
    }

    fn columns_name(&self) -> Vec<String> {
        self.columns.iter().map(|x| x.name.clone()).collect()
    }

    /// pt-compatible WHERE clause generation.
    /// Matches pt-table-checksum's `TableNibbler::generate_cmp_where` exactly.
    ///
    /// `cmp_type`: one of `">"`, `">="`, `"<"`, `"<="`
    ///
    /// For `>=` / `<=`: last column keeps the `=`, prefix columns strip it.
    /// For `>` / `<`: all columns use the strict operator.
    ///
    /// Nullable columns always produce 2 `?` placeholders (bind the value twice),
    /// letting MySQL evaluate `? IS NULL` at runtime — identical to pt.
    fn generate_cmp_where(
        &self,
        values: &[crate::db::MappedValueType],
        cmp_type: &str,
    ) -> (String, Vec<crate::db::MappedValueType>) {
        let cmp = cmp_type.replace('=', "");
        let has_eq = cmp_type.contains('=');
        let n = self.columns.len();
        let mut parts = vec![];
        let mut binds = vec![];

        for i in 0..n {
            let mut conditions = vec![];
            let is_last = i == n - 1;

            for j in 0..i {
                let col = &self.columns[j].name;
                if self.columns[j].nullable {
                    conditions.push(format!(
                        "((? IS NULL AND `{col}` IS NULL) OR (`{col}` = ?))"
                    ));
                    binds.push(values[j].clone());
                    binds.push(values[j].clone());
                } else {
                    conditions.push(format!("`{col}` = ?"));
                    binds.push(values[j].clone());
                }
            }

            let col = &self.columns[i].name;
            if self.columns[i].nullable {
                if has_eq && is_last {
                    conditions.push(format!("(? IS NULL OR `{col}` {cmp_type} ?)"));
                } else if cmp.contains('>') {
                    conditions.push(format!(
                        "((? IS NULL AND `{col}` IS NOT NULL) OR (`{col}` {cmp} ?))"
                    ));
                } else {
                    conditions.push(format!(
                        "((? IS NOT NULL AND `{col}` IS NULL) OR (`{col}` {cmp} ?))"
                    ));
                }
                binds.push(values[i].clone());
                binds.push(values[i].clone());
            } else {
                let op = if has_eq && is_last { cmp_type } else { &cmp };
                // DESC 列在索引中的物理顺序与值升序相反，比较符需翻转。
                let op = if self.descs.get(i).copied().unwrap_or(false) {
                    flip_cmp(op)
                } else {
                    op
                };
                conditions.push(format!("`{col}` {op} ?"));
                binds.push(values[i].clone());
            }

            parts.push(format!("({})", conditions.join(" AND ")));
        }

        let result = format!("({})", parts.join(" OR "));
        (result, binds)
    }

    /// Lower bound for checksum query: `>=` (closed interval, pt-compatible).
    pub fn nibble_where_lower_clause(
        &self,
        values: &[crate::db::MappedValueType],
    ) -> (String, Vec<crate::db::MappedValueType>) {
        self.generate_cmp_where(values, ">=")
    }

    /// Lower bound with `>` (open interval), used by re_split sub-segments
    /// to avoid double-counting the boundary row.
    pub fn nibble_where_lower_clause_exclusive(
        &self,
        values: &[crate::db::MappedValueType],
    ) -> (String, Vec<crate::db::MappedValueType>) {
        self.generate_cmp_where(values, ">")
    }

    /// Upper bound for checksum query: `<=` (closed interval, pt-compatible).
    pub fn nibble_where_upper_clause(
        &self,
        values: &[crate::db::MappedValueType],
    ) -> (String, Vec<crate::db::MappedValueType>) {
        self.generate_cmp_where(values, "<=")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::db::MappedValueType;
    use sqlparser::ast::{DataType, EnumMember};

    fn col(name: &str, nullable: bool) -> ColumnInfo {
        ColumnInfo {
            name: name.to_string(),
            data_type: DataType::Int(None),
            nullable,
            is_inc: false,
        }
    }

    fn enum_col(name: &str) -> ColumnInfo {
        ColumnInfo {
            name: name.to_string(),
            data_type: DataType::Enum(
                vec![
                    EnumMember::Name("a".to_string()),
                    EnumMember::Name("b".to_string()),
                ],
                None,
            ),
            nullable: false,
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

    fn idx_desc(name: &str, columns: Vec<ColumnInfo>, descs: Vec<bool>) -> BestIndex {
        BestIndex {
            name: name.to_string(),
            columns,
            descs,
        }
    }

    fn bind_i64s(binds: &[MappedValueType]) -> Vec<i64> {
        binds
            .iter()
            .map(|v| match v {
                MappedValueType::I64(n) => *n,
                _ => panic!("expected I64, got {:?}", v),
            })
            .collect()
    }

    // ─── quoted_columns_str ───

    #[test]
    fn quoted_columns_str_single() {
        let bi = idx("PRIMARY", vec![col("id", false)]);
        assert_eq!(bi.quoted_columns_str(", "), "`id`");
    }

    #[test]
    fn quoted_columns_str_multi() {
        let bi = idx(
            "PRIMARY",
            vec![col("a", false), col("b", false), col("c", false)],
        );
        assert_eq!(bi.quoted_columns_str(", "), "`a`, `b`, `c`");
    }

    // ─── order_by_str ───

    #[test]
    fn order_by_str_normal_columns() {
        let bi = idx("PRIMARY", vec![col("a", false), col("b", false)]);
        assert_eq!(bi.order_by_str(", "), "`a`, `b`");
    }

    #[test]
    fn order_by_str_enum_column_no_concat() {
        let bi = idx(
            "idx",
            vec![col("a", false), enum_col("status"), col("b", false)],
        );
        assert_eq!(bi.order_by_str(", "), "`a`, `status`, `b`");
    }

    #[test]
    fn order_by_str_desc_column() {
        let bi = idx_desc(
            "PRIMARY",
            vec![col("a", false), col("b", false)],
            vec![false, true],
        );
        assert_eq!(bi.order_by_str(", "), "`a`, `b` DESC");
    }

    #[test]
    fn force_asc_clears_desc_flags() {
        let mut bi = idx_desc(
            "PRIMARY",
            vec![col("a", false), col("b", false)],
            vec![false, true],
        );
        bi.force_asc();
        assert_eq!(bi.descs, vec![false, false]);
        assert_eq!(bi.order_by_str(", "), "`a`, `b`");
    }

    #[test]
    fn force_asc_flips_cmp_where_back_to_ascending() {
        let mut bi = idx_desc("PRIMARY", vec![col("id", false)], vec![true]);
        let (desc_sql, _) = bi.nibble_where_lower_clause(&[MappedValueType::I64(10)]);
        assert!(desc_sql.contains("<="), "DESC 列应翻转比较符: {desc_sql}");

        bi.force_asc();
        let (asc_sql, _) = bi.nibble_where_lower_clause(&[MappedValueType::I64(10)]);
        assert!(
            asc_sql.contains(">="),
            "force_asc 后应回到升序比较符: {asc_sql}"
        );
        assert!(!asc_sql.contains("<="), "不应再有降序比较符: {asc_sql}");
    }

    #[test]
    fn force_asc_handles_mixed_directions() {
        let mut bi = idx_desc(
            "uk",
            vec![col("a", false), col("b", false), col("c", false)],
            vec![false, true, true],
        );
        assert_eq!(bi.order_by_str(", "), "`a`, `b` DESC, `c` DESC");

        bi.force_asc();
        assert_eq!(bi.descs, vec![false, false, false]);
        assert_eq!(bi.order_by_str(", "), "`a`, `b`, `c`");

        // upper bound 在降序列上会被翻成 >=，抹平后必须全部回到 <=
        let (sql, _) = bi.nibble_where_upper_clause(&[
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ]);
        assert!(sql.contains("<="), "抹平后应为闭区间 <=: {sql}");
        assert!(!sql.contains(">="), "不应残留降序比较符: {sql}");
    }

    #[test]
    fn lower_clause_desc_flips_operator() {
        let bi = idx_desc(
            "PRIMARY",
            vec![col("a", false), col("b", false)],
            vec![false, true],
        );
        let (sql, binds) = bi.nibble_where_lower_clause(&[
            MappedValueType::I64(1),
            MappedValueType::Char("x".into()),
        ]);
        assert_eq!(sql, "((`a` > ?) OR (`a` = ? AND `b` <= ?))");
        assert_eq!(binds.len(), 3);
    }

    #[test]
    fn upper_clause_desc_flips_operator() {
        let bi = idx_desc(
            "PRIMARY",
            vec![col("a", false), col("b", false)],
            vec![false, true],
        );
        let (sql, binds) = bi.nibble_where_upper_clause(&[
            MappedValueType::I64(1),
            MappedValueType::Char("x".into()),
        ]);
        assert_eq!(sql, "((`a` < ?) OR (`a` = ? AND `b` >= ?))");
        assert_eq!(binds.len(), 3);
    }

    // ─── generate_cmp_where: >= (lower bound, pt-compatible) ───
    // Expected values from pt-table-checksum's TableNibbler::generate_cmp_where实跑

    #[test]
    fn lower_single_non_nullable() {
        // pt: 1col non-null >= → ((`id` >= ?))
        let bi = idx("PRIMARY", vec![col("id", false)]);
        let (sql, binds) = bi.nibble_where_lower_clause(&[MappedValueType::I64(42)]);
        assert_eq!(sql, "((`id` >= ?))");
        assert_eq!(bind_i64s(&binds), vec![42]);
    }

    #[test]
    fn lower_single_nullable() {
        // pt: 1col nullable >= → (((? IS NULL OR `id` >= ?)))
        let bi = idx("PRIMARY", vec![col("id", true)]);
        let (sql, binds) = bi.nibble_where_lower_clause(&[MappedValueType::I64(42)]);
        assert_eq!(sql, "(((? IS NULL OR `id` >= ?)))");
        assert_eq!(binds.len(), 2);
    }

    #[test]
    fn lower_single_nullable_null_value() {
        // pt: 1col nullable >= with NULL → (((? IS NULL OR `id` >= ?)))
        // ? binds to NULL, so `? IS NULL` → TRUE, entire clause → TRUE
        let bi = idx("PRIMARY", vec![col("id", true)]);
        let (sql, binds) = bi.nibble_where_lower_clause(&[MappedValueType::Null]);
        assert_eq!(sql, "(((? IS NULL OR `id` >= ?)))");
        assert_eq!(binds.len(), 2);
        assert!(binds[0].is_null());
        assert!(binds[1].is_null());
    }

    #[test]
    fn lower_two_non_nullable() {
        // pt: 2col(nn,nn) >= → ((`a` > ?) OR (`a` = ? AND `b` >= ?))
        let bi = idx("idx", vec![col("a", false), col("b", false)]);
        let (sql, binds) =
            bi.nibble_where_lower_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(sql, "((`a` > ?) OR (`a` = ? AND `b` >= ?))");
        assert_eq!(bind_i64s(&binds), vec![1, 1, 2]);
    }

    #[test]
    fn lower_two_nullable_first() {
        // pt: 2col(y,nn) >= → ((((? IS NULL AND `a` IS NOT NULL) OR (`a` > ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` >= ?))
        let bi = idx("idx", vec![col("a", true), col("b", false)]);
        let (sql, binds) =
            bi.nibble_where_lower_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(
            sql,
            "((((? IS NULL AND `a` IS NOT NULL) OR (`a` > ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` >= ?))"
        );
        assert_eq!(binds.len(), 5);
    }

    #[test]
    fn lower_two_nullable_second() {
        // pt: 2col(nn,y) >= → ((`a` > ?) OR (`a` = ? AND (? IS NULL OR `b` >= ?)))
        let bi = idx("idx", vec![col("a", false), col("b", true)]);
        let (sql, binds) =
            bi.nibble_where_lower_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(sql, "((`a` > ?) OR (`a` = ? AND (? IS NULL OR `b` >= ?)))");
        assert_eq!(binds.len(), 4);
    }

    #[test]
    fn lower_two_both_nullable() {
        // pt: 2col(y,y) >= → ((((? IS NULL AND `a` IS NOT NULL) OR (`a` > ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND (? IS NULL OR `b` >= ?)))
        let bi = idx("idx", vec![col("a", true), col("b", true)]);
        let (sql, binds) =
            bi.nibble_where_lower_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(
            sql,
            "((((? IS NULL AND `a` IS NOT NULL) OR (`a` > ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND (? IS NULL OR `b` >= ?)))"
        );
        assert_eq!(binds.len(), 6);
    }

    #[test]
    fn lower_three_non_nullable() {
        // pt: 3col(nn,nn,nn) >= → ((`a` > ?) OR (`a` = ? AND `b` > ?) OR (`a` = ? AND `b` = ? AND `c` >= ?))
        let bi = idx(
            "idx",
            vec![col("a", false), col("b", false), col("c", false)],
        );
        let (sql, binds) = bi.nibble_where_lower_clause(&[
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ]);
        assert_eq!(
            sql,
            "((`a` > ?) OR (`a` = ? AND `b` > ?) OR (`a` = ? AND `b` = ? AND `c` >= ?))"
        );
        assert_eq!(bind_i64s(&binds), vec![1, 1, 2, 1, 2, 3]);
    }

    #[test]
    fn lower_three_mixed_y_nn_y() {
        // pt: 3col(y,nn,y) >=
        let bi = idx("idx", vec![col("a", true), col("b", false), col("c", true)]);
        let (sql, binds) = bi.nibble_where_lower_clause(&[
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ]);
        assert_eq!(
            sql,
            "((((? IS NULL AND `a` IS NOT NULL) OR (`a` > ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` > ?) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` = ? AND (? IS NULL OR `c` >= ?)))"
        );
        assert_eq!(binds.len(), 10);
    }

    // ─── generate_cmp_where: <= (upper bound, pt-compatible) ───

    #[test]
    fn upper_single_non_nullable() {
        // pt: 1col non-null <= → ((`id` <= ?))
        let bi = idx("PRIMARY", vec![col("id", false)]);
        let (sql, binds) = bi.nibble_where_upper_clause(&[MappedValueType::I64(42)]);
        assert_eq!(sql, "((`id` <= ?))");
        assert_eq!(bind_i64s(&binds), vec![42]);
    }

    #[test]
    fn upper_single_nullable() {
        // pt: 1col nullable <= → (((? IS NULL OR `id` <= ?)))
        let bi = idx("PRIMARY", vec![col("id", true)]);
        let (sql, binds) = bi.nibble_where_upper_clause(&[MappedValueType::I64(42)]);
        assert_eq!(sql, "(((? IS NULL OR `id` <= ?)))");
        assert_eq!(binds.len(), 2);
    }

    #[test]
    fn upper_single_nullable_null_value() {
        // pt: 1col nullable <= with NULL → (((? IS NULL OR `id` <= ?)))
        let bi = idx("PRIMARY", vec![col("id", true)]);
        let (sql, binds) = bi.nibble_where_upper_clause(&[MappedValueType::Null]);
        assert_eq!(sql, "(((? IS NULL OR `id` <= ?)))");
        assert_eq!(binds.len(), 2);
        assert!(binds[0].is_null());
    }

    #[test]
    fn upper_two_non_nullable() {
        // pt: 2col(nn,nn) <= → ((`a` < ?) OR (`a` = ? AND `b` <= ?))
        let bi = idx("idx", vec![col("a", false), col("b", false)]);
        let (sql, binds) =
            bi.nibble_where_upper_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(sql, "((`a` < ?) OR (`a` = ? AND `b` <= ?))");
        assert_eq!(bind_i64s(&binds), vec![1, 1, 2]);
    }

    #[test]
    fn upper_two_nullable_first() {
        // pt: 2col(y,nn) <= → ((((? IS NOT NULL AND `a` IS NULL) OR (`a` < ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` <= ?))
        let bi = idx("idx", vec![col("a", true), col("b", false)]);
        let (sql, binds) =
            bi.nibble_where_upper_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(
            sql,
            "((((? IS NOT NULL AND `a` IS NULL) OR (`a` < ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` <= ?))"
        );
        assert_eq!(binds.len(), 5);
    }

    #[test]
    fn upper_two_nullable_second() {
        // pt: 2col(nn,y) <= → ((`a` < ?) OR (`a` = ? AND (? IS NULL OR `b` <= ?)))
        let bi = idx("idx", vec![col("a", false), col("b", true)]);
        let (sql, binds) =
            bi.nibble_where_upper_clause(&[MappedValueType::I64(1), MappedValueType::I64(2)]);
        assert_eq!(sql, "((`a` < ?) OR (`a` = ? AND (? IS NULL OR `b` <= ?)))");
        assert_eq!(binds.len(), 4);
    }

    #[test]
    fn upper_three_non_nullable() {
        // pt: 3col(nn,nn,nn) <= → ((`a` < ?) OR (`a` = ? AND `b` < ?) OR (`a` = ? AND `b` = ? AND `c` <= ?))
        let bi = idx(
            "idx",
            vec![col("a", false), col("b", false), col("c", false)],
        );
        let (sql, binds) = bi.nibble_where_upper_clause(&[
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ]);
        assert_eq!(
            sql,
            "((`a` < ?) OR (`a` = ? AND `b` < ?) OR (`a` = ? AND `b` = ? AND `c` <= ?))"
        );
        assert_eq!(bind_i64s(&binds), vec![1, 1, 2, 1, 2, 3]);
    }

    #[test]
    fn upper_three_mixed_y_nn_y() {
        // pt: 3col(y,nn,y) <=
        let bi = idx("idx", vec![col("a", true), col("b", false), col("c", true)]);
        let (sql, binds) = bi.nibble_where_upper_clause(&[
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ]);
        assert_eq!(
            sql,
            "((((? IS NOT NULL AND `a` IS NULL) OR (`a` < ?))) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` < ?) OR (((? IS NULL AND `a` IS NULL) OR (`a` = ?)) AND `b` = ? AND (? IS NULL OR `c` <= ?)))"
        );
        assert_eq!(binds.len(), 10);
    }

    // ─── generate_cmp_where: > (strict, for boundary finding) ───
}
