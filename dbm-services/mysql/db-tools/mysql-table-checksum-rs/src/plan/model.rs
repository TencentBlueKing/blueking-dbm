use crate::{config, db};
use sqlx::encode::IsNull;
use sqlx::error::BoxDynError;
use sqlx::mysql::{MySqlTypeInfo, MySqlValueRef};
use sqlx::sqlite::{SqliteTypeInfo, SqliteValueRef};
use sqlx::{AssertSqlSafe, MySql, Pool, Sqlite};
use std::str::FromStr;
use strum::{Display, EnumString};

#[derive(Debug, Display, Clone, PartialEq, EnumString)]
pub enum ChunkStatus {
    #[strum(serialize = "pending")]
    Pending,
    #[strum(serialize = "doing")]
    Doing,
    #[strum(serialize = "done")]
    Done,
    #[strum(serialize = "skip")]
    Skip,
}
impl sqlx::Type<MySql> for ChunkStatus {
    fn type_info() -> MySqlTypeInfo {
        <String as sqlx::Type<MySql>>::type_info()
    }
    fn compatible(ty: &MySqlTypeInfo) -> bool {
        <String as sqlx::Type<MySql>>::compatible(ty)
    }
}

impl<'r> sqlx::Decode<'r, MySql> for ChunkStatus {
    fn decode(value: MySqlValueRef<'r>) -> anyhow::Result<Self, BoxDynError> {
        let s = <String as sqlx::Decode<MySql>>::decode(value)?;
        ChunkStatus::from_str(&s).map_err(Into::into)
    }
}

impl sqlx::Encode<'_, MySql> for ChunkStatus {
    fn encode_by_ref(&self, buf: &mut Vec<u8>) -> anyhow::Result<IsNull, BoxDynError> {
        <String as sqlx::Encode<'_, MySql>>::encode_by_ref(&self.to_string(), buf)
    }
}

impl sqlx::Type<Sqlite> for ChunkStatus {
    fn type_info() -> SqliteTypeInfo {
        <String as sqlx::Type<Sqlite>>::type_info()
    }
}

impl<'r> sqlx::Decode<'r, Sqlite> for ChunkStatus {
    fn decode(value: SqliteValueRef<'r>) -> anyhow::Result<Self, BoxDynError> {
        let s = <String as sqlx::Decode<Sqlite>>::decode(value)?;
        ChunkStatus::from_str(&s).map_err(Into::into)
    }
}

impl sqlx::Encode<'_, Sqlite> for ChunkStatus {
    fn encode_by_ref(
        &self,
        buf: &mut sqlx::sqlite::SqliteArgumentsBuffer,
    ) -> anyhow::Result<IsNull, BoxDynError> {
        <String as sqlx::Encode<'_, Sqlite>>::encode_by_ref(&self.to_string(), buf)
    }
}

#[derive(Debug, Display, Clone, EnumString)]
pub enum SkipReason {
    #[strum(serialize = "no_table_status")]
    NoTableStatus,
    #[strum(serialize = "unsupported_engine")]
    UnsupportedEngine,
    #[strum(serialize = "no_suitable_index")]
    NoSuitableIndex,
    #[strum(serialize = "schema_mismatch")]
    SchemaMismatch,
    /// 数据字典里有这张表，但引擎层面读不了：
    /// ibd 文件丢失、tablespace 未 attach / 已 discard、MyISAM 崩溃标记等。
    #[strum(serialize = "table_unreadable")]
    TableUnreadable,
}

impl SkipReason {
    /// 结果表中 this_cnt / master_cnt 的约定负值，用于区分跳过原因。
    ///
    /// | 值  | 含义                |
    /// |-----|---------------------|
    /// | -1  | 引擎不支持 (非 InnoDB) |
    /// | -2  | 无合适索引 (无 PK/UK)  |
    /// | -3  | 表结构不一致           |
    /// | -4  | 无 table status / 表已消失 |
    /// | -5  | 表存在但引擎无法读取     |
    pub fn as_skip_cnt(&self) -> i64 {
        match self {
            SkipReason::UnsupportedEngine => -1,
            SkipReason::NoSuitableIndex => -2,
            SkipReason::SchemaMismatch => -3,
            SkipReason::NoTableStatus => -4,
            SkipReason::TableUnreadable => -5,
        }
    }
}

impl sqlx::Type<MySql> for SkipReason {
    fn type_info() -> MySqlTypeInfo {
        <String as sqlx::Type<MySql>>::type_info()
    }
    fn compatible(ty: &MySqlTypeInfo) -> bool {
        <String as sqlx::Type<MySql>>::compatible(ty)
    }
}

impl<'r> sqlx::Decode<'r, MySql> for SkipReason {
    fn decode(value: MySqlValueRef<'r>) -> anyhow::Result<Self, BoxDynError> {
        let s = <String as sqlx::Decode<MySql>>::decode(value)?;
        SkipReason::from_str(&s).map_err(Into::into)
    }
}

impl sqlx::Encode<'_, MySql> for SkipReason {
    fn encode_by_ref(&self, buf: &mut Vec<u8>) -> anyhow::Result<IsNull, BoxDynError> {
        <String as sqlx::Encode<'_, MySql>>::encode_by_ref(&self.to_string(), buf)
    }
}

impl sqlx::Type<Sqlite> for SkipReason {
    fn type_info() -> SqliteTypeInfo {
        <String as sqlx::Type<Sqlite>>::type_info()
    }
}

impl<'r> sqlx::Decode<'r, Sqlite> for SkipReason {
    fn decode(value: SqliteValueRef<'r>) -> anyhow::Result<Self, BoxDynError> {
        let s = <String as sqlx::Decode<Sqlite>>::decode(value)?;
        SkipReason::from_str(&s).map_err(Into::into)
    }
}

impl sqlx::Encode<'_, Sqlite> for SkipReason {
    fn encode_by_ref(
        &self,
        buf: &mut sqlx::sqlite::SqliteArgumentsBuffer,
    ) -> anyhow::Result<IsNull, BoxDynError> {
        <String as sqlx::Encode<'_, Sqlite>>::encode_by_ref(&self.to_string(), buf)
    }
}

#[derive(Debug, Clone)]
pub struct ChunkPlanRecord {
    pub db: String,
    pub tbl: String,
    pub chunk_no: i64,
    pub chunk_index: String,
    pub chunk_rows: i64,
    pub lower_bound: Option<String>,
    pub upper_bound: Option<String>,
    /// 下一个 chunk 的起始 bound，用于 advance 持久化。
    /// 为 None 表示这是最后一个 chunk。
    pub next_bound: Option<String>,
}

impl ChunkPlanRecord {
    pub fn new(
        db: impl Into<String>,
        tbl: impl Into<String>,
        chunk_no: i64,
        chunk_index: impl Into<String>,
        chunk_rows: i64,
        lower: Option<String>,
        upper: Option<String>,
        next_bound: Option<String>,
    ) -> Self {
        Self {
            db: db.into(),
            tbl: tbl.into(),
            chunk_no,
            chunk_index: chunk_index.into(),
            chunk_rows,
            lower_bound: lower,
            upper_bound: upper,
            next_bound,
        }
    }

    /// 将内部 boundary 转换为 pt-table-checksum 兼容的序列化格式。
    ///
    /// pt 存储的是**按 WHERE 占位符口径展开后**的 bind 值列表，不是原始列值。
    /// 展开规则与 `generate_cmp_where` 的 `@r_scols` 一致：
    /// - nullable 列每次出现产生 2 个 bind（`? IS NULL` + `col op ?`）
    /// - non-nullable 列每次出现产生 1 个 bind
    /// 三角展开：行 i = 前 i 列的等值 bind + 第 i 列的比较 bind。
    ///
    /// pt-table-sync 的 `diff_where` 逐个替换 `?`，值的个数必须等于占位符数。
    ///
    /// 转义规则：`,` → `\,`，`\N` → `\\N`，NULL → `\N`。
    ///
    /// 返回 `Vec<u8>` 而非 `String`，因为 Binary 列的 boundary 可能包含非 UTF-8 字节，
    /// 结果表的 lower_boundary/upper_boundary 列类型为 BLOB。
    pub fn to_pt_boundary(
        &self,
        best_index: &db::BestIndex,
    ) -> anyhow::Result<(Option<Vec<u8>>, Option<Vec<u8>>)> {
        let lower = self
            .lower_bound
            .as_ref()
            .map(|s| pt_nibble_serialize_bound(s, &best_index.columns))
            .transpose()?;
        let upper = self
            .upper_bound
            .as_ref()
            .map(|s| pt_nibble_serialize_bound(s, &best_index.columns))
            .transpose()?;
        Ok((lower, upper))
    }
}

#[derive(Debug, Clone, sqlx::FromRow)]
pub struct TableChunkIter {
    pub db: String,
    pub tbl: String,
    pub chunk_no: i64,
    pub chunk_index: String,
    pub chunk_size: i64,
    pub chunk_rows: i64,
    pub current_bound: Option<String>,
    pub status: ChunkStatus,
    pub skip_reason: Option<SkipReason>,
    pub remark: Option<String>,
    /// 这条进度所属的分块方向（`force_asc` / `native`）。
    /// 空串表示旧版本遗留、模式未知，resume 时应拒绝续跑。
    pub index_order: String,
}
impl TableChunkIter {
    /// 从 SQLite chunk_iter 表读取指定表的迭代器状态。
    pub async fn load(pool: &Pool<Sqlite>, db: &str, tbl: &str) -> anyhow::Result<Self> {
        let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
        let row = sqlx::query_as::<_, Self>(AssertSqlSafe(format!(
            "SELECT db, tbl, chunk_no, chunk_index, chunk_size, chunk_rows, current_bound, status, skip_reason, remark, index_order \
             FROM \"{tbl_name}\" WHERE db = ? AND tbl = ?"
        )))
        .bind(db)
        .bind(tbl)
        .fetch_one(pool)
        .await?;
        Ok(row)
    }

    pub async fn insert(&self, pool: &Pool<Sqlite>) -> anyhow::Result<()> {
        let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
        sqlx::query(AssertSqlSafe(format!(
            "INSERT INTO \"{tbl_name}\" (db, tbl, chunk_no, chunk_index, chunk_size, chunk_rows, current_bound, status, skip_reason, remark, index_order) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )))
        .bind(&self.db)
        .bind(&self.tbl)
        .bind(self.chunk_no)
        .bind(&self.chunk_index)
        .bind(self.chunk_size)
        .bind(self.chunk_rows)
        .bind(&self.current_bound)
        .bind(&self.status)
        .bind(&self.skip_reason)
        .bind(&self.remark)
        .bind(&self.index_order)
        .execute(pool)
        .await?;
        Ok(())
    }

    /// 流式产生下一个 chunk 的 `ChunkPlanRecord`，并推进内存状态。
    ///
    /// 内存状态（`current_bound`/`chunk_no`）会立即推进，但不写 DB。
    /// 调用方在 chunk 完全处理完后应调用 `TableChunkIter::advance` 持久化。
    /// 返回 `None` 表示迭代结束。
    ///
    /// `mysql_pool` 用于查询源表的边界值（boundary query 跑在业务 MySQL 上）。
    pub async fn next(
        &mut self,
        mysql_pool: &Pool<MySql>,
        best_index: &db::BestIndex,
    ) -> anyhow::Result<Option<ChunkPlanRecord>> {
        if self.status == ChunkStatus::Done || self.status == ChunkStatus::Skip {
            return Ok(None);
        }

        let current_values: Option<Vec<db::MappedValueType>> = self
            .current_bound
            .as_ref()
            .map(|s| serde_json::from_str(s))
            .transpose()?;

        let (upper, next_lower) = crate::plan::boundary::query_next_boundary(
            mysql_pool,
            &self.db,
            &self.tbl,
            best_index,
            self.chunk_rows,
            current_values.as_deref(),
        )
        .await?;

        let chunk_no = self.chunk_no;
        let lower_bound = self.current_bound.clone();
        let upper_bound = upper
            .as_ref()
            .map(|v| serde_json::to_string(v))
            .transpose()?;
        let next_bound = next_lower
            .as_ref()
            .map(|v| serde_json::to_string(v))
            .transpose()?;

        let record = ChunkPlanRecord::new(
            self.db.clone(),
            self.tbl.clone(),
            chunk_no,
            self.chunk_index.clone(),
            self.chunk_rows,
            lower_bound,
            upper_bound,
            next_bound.clone(),
        );

        // 推进内存状态，不写 DB
        self.current_bound = next_bound;
        self.chunk_no += 1;
        if next_lower.is_none() {
            self.status = ChunkStatus::Done;
        }

        Ok(Some(record))
    }

    /// 根据已完成的 `ChunkPlanRecord` 推进迭代器状态并持久化到 SQLite。
    ///
    /// `next_bound` 作为下一次迭代的 `current_bound`。
    /// `next_bound` 为 `None` 时表示最后一个 chunk，标记迭代完成。
    pub async fn advance(pool: &Pool<Sqlite>, record: &ChunkPlanRecord) -> anyhow::Result<()> {
        let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
        match &record.next_bound {
            Some(_) => {
                sqlx::query(AssertSqlSafe(format!(
                    "UPDATE \"{tbl_name}\" SET chunk_no = ?, current_bound = ?, status = ? WHERE db = ? AND tbl = ?"
                )))
                .bind(record.chunk_no + 1)
                .bind(&record.next_bound)
                .bind(ChunkStatus::Doing)
                .bind(&record.db)
                .bind(&record.tbl)
                .execute(pool)
                .await?;
            }
            None => {
                sqlx::query(AssertSqlSafe(format!(
                    "UPDATE \"{tbl_name}\" SET status = ? WHERE db = ? AND tbl = ?"
                )))
                .bind(ChunkStatus::Done)
                .bind(&record.db)
                .bind(&record.tbl)
                .execute(pool)
                .await?;
            }
        }
        Ok(())
    }

    /// 完成后清理：删除 SQLite 中的 chunk_iter 表。
    pub async fn cleanup(pool: &Pool<Sqlite>) -> anyhow::Result<()> {
        let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
        sqlx::query(AssertSqlSafe(format!(
            "DROP TABLE IF EXISTS \"{tbl_name}\""
        )))
        .execute(pool)
        .await?;
        Ok(())
    }
}

/// 将 JSON boundary 按三角展开转换为 pt 兼容的字节序列。
fn pt_nibble_serialize_bound(raw: &str, columns: &[db::ColumnInfo]) -> anyhow::Result<Vec<u8>> {
    let values: Vec<db::MappedValueType> = serde_json::from_str(raw)?;
    let expanded = pt_nibble_expand_binds(&values, columns);
    let parts: Vec<Vec<u8>> = expanded.into_iter().map(pt_serialize_value).collect();
    Ok(join_bytes(&parts, b','))
}

/// 按 pt `generate_cmp_where` 的三角展开规则，将逻辑值列表扩展为 bind 参数列表。
///
/// 三角展开：n 列索引生成 n 行 OR 条件，行 i = 前 i 列等值 + 第 i 列比较。
/// nullable 列每次出现 2 个 bind，non-nullable 1 个。
fn pt_nibble_expand_binds(
    values: &[db::MappedValueType],
    columns: &[db::ColumnInfo],
) -> Vec<db::MappedValueType> {
    let n = values.len();
    let mut binds = vec![];

    for i in 0..n {
        for j in 0..i {
            binds.push(values[j].clone());
            if columns[j].nullable {
                binds.push(values[j].clone());
            }
        }
        binds.push(values[i].clone());
        if columns[i].nullable {
            binds.push(values[i].clone());
        }
    }

    binds
}

/// 将单个 MappedValueType 转换为字节串并做 pt 转义。
fn pt_serialize_value(v: db::MappedValueType) -> Vec<u8> {
    let raw = match v {
        db::MappedValueType::I64(n) => n.to_string().into_bytes(),
        db::MappedValueType::U64(n) => n.to_string().into_bytes(),
        db::MappedValueType::F64(n) => n.to_string().into_bytes(),
        db::MappedValueType::Char(s) => s.into_bytes(),
        db::MappedValueType::Binary(b) => b,
        db::MappedValueType::Null => return b"\\N".to_vec(),
    };
    pt_escape(raw)
}

/// pt-table-checksum 的 serialize_list 转义规则（与 pt 顺序一致）：
/// 1. `,` → `\,`
/// 2. `\N` → `\\N`
fn pt_escape(input: Vec<u8>) -> Vec<u8> {
    // 与 pt-table-checksum serialize_list 保持一致的顺序
    // 第一遍：转义 , → \,
    let mut buf = Vec::with_capacity(input.len());
    for &b in &input {
        if b == b',' {
            buf.extend_from_slice(b"\\,");
        } else {
            buf.push(b);
        }
    }
    // 第二遍：转义 \N → \\N
    let mut result = Vec::with_capacity(buf.len());
    let mut i = 0;
    while i < buf.len() {
        if i + 1 < buf.len() && buf[i] == b'\\' && buf[i + 1] == b'N' {
            result.extend_from_slice(b"\\\\N");
            i += 2;
        } else {
            result.push(buf[i]);
            i += 1;
        }
    }
    result
}

/// 用单个字节做分隔符 join 多个 Vec<u8>。
fn join_bytes(parts: &[Vec<u8>], sep: u8) -> Vec<u8> {
    let total: usize = parts.iter().map(|p| p.len()).sum::<usize>() + parts.len().saturating_sub(1);
    let mut result = Vec::with_capacity(total);
    for (i, part) in parts.iter().enumerate() {
        if i > 0 {
            result.push(sep);
        }
        result.extend_from_slice(part);
    }
    result
}

#[cfg(test)]
#[allow(warnings)]
mod tests {
    use super::*;
    use crate::db::ColumnInfo;
    use crate::db::MappedValueType;
    use sqlparser::ast::DataType;

    fn col(name: &str, nullable: bool) -> ColumnInfo {
        ColumnInfo {
            name: name.to_string(),
            data_type: DataType::Int(None),
            nullable,
            is_inc: false,
        }
    }

    // ── pt_escape ──────────────────────────────────────────────

    #[test]
    fn pt_escape_no_special_chars() {
        assert_eq!(pt_escape(b"hello".to_vec()), b"hello");
    }

    #[test]
    fn pt_escape_comma() {
        assert_eq!(pt_escape(b"a,b,c".to_vec()), b"a\\,b\\,c");
    }

    #[test]
    fn pt_escape_backslash_n() {
        assert_eq!(pt_escape(b"a\\Nb".to_vec()), b"a\\\\Nb");
    }

    #[test]
    fn pt_escape_comma_and_backslash_n() {
        assert_eq!(pt_escape(b"a,\\N,b".to_vec()), b"a\\,\\\\N\\,b");
    }

    #[test]
    fn pt_escape_binary_no_special() {
        let input = vec![0x00, 0x01, 0x02, 0xFF];
        assert_eq!(pt_escape(input.clone()), input);
    }

    #[test]
    fn pt_escape_empty() {
        assert_eq!(pt_escape(vec![]), Vec::<u8>::new());
    }

    // ── pt_serialize_value ─────────────────────────────────────

    #[test]
    fn serialize_value_i64() {
        assert_eq!(pt_serialize_value(MappedValueType::I64(-42)), b"-42");
    }

    #[test]
    fn serialize_value_u64() {
        assert_eq!(pt_serialize_value(MappedValueType::U64(123)), b"123");
    }

    #[test]
    fn serialize_value_f64() {
        assert_eq!(pt_serialize_value(MappedValueType::F64(32.14)), b"32.14");
    }

    #[test]
    fn serialize_value_char_plain() {
        assert_eq!(
            pt_serialize_value(MappedValueType::Char("hello".to_string())),
            b"hello"
        );
    }

    #[test]
    fn serialize_value_char_with_comma() {
        assert_eq!(
            pt_serialize_value(MappedValueType::Char("a,b".to_string())),
            b"a\\,b"
        );
    }

    #[test]
    fn serialize_value_char_with_backslash_n() {
        assert_eq!(
            pt_serialize_value(MappedValueType::Char("x\\Ny".to_string())),
            b"x\\\\Ny"
        );
    }

    #[test]
    fn serialize_value_binary() {
        assert_eq!(
            pt_serialize_value(MappedValueType::Binary(vec![1, 2, 3])),
            vec![1, 2, 3]
        );
    }

    #[test]
    fn serialize_value_binary_with_comma() {
        assert_eq!(
            pt_serialize_value(MappedValueType::Binary(b"x,y".to_vec())),
            b"x\\,y"
        );
    }

    #[test]
    fn serialize_value_null() {
        assert_eq!(pt_serialize_value(MappedValueType::Null), b"\\N");
    }

    // ── join_bytes ─────────────────────────────────────────────

    #[test]
    fn join_bytes_multiple() {
        let parts = vec![b"a".to_vec(), b"bb".to_vec(), b"ccc".to_vec()];
        assert_eq!(join_bytes(&parts, b','), b"a,bb,ccc");
    }

    #[test]
    fn join_bytes_single() {
        let parts = vec![b"only".to_vec()];
        assert_eq!(join_bytes(&parts, b','), b"only");
    }

    #[test]
    fn join_bytes_empty() {
        let parts: Vec<Vec<u8>> = vec![];
        assert_eq!(join_bytes(&parts, b','), Vec::<u8>::new());
    }

    // ── pt_nibble_expand_binds ─────────────────────────────────

    #[test]
    fn expand_single_non_nullable() {
        let values = vec![MappedValueType::I64(1)];
        let columns = vec![col("a", false)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 1);
    }

    #[test]
    fn expand_single_nullable() {
        let values = vec![MappedValueType::I64(1)];
        let columns = vec![col("a", true)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 2);
    }

    #[test]
    fn expand_two_non_nullable() {
        // i=0: push a           → [a]
        // i=1: push a, push b   → [a, a, b]
        let values = vec![MappedValueType::I64(10), MappedValueType::I64(20)];
        let columns = vec![col("a", false), col("b", false)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 3);
    }

    #[test]
    fn expand_two_first_nullable() {
        // i=0: push a, push a (nullable)                → [a, a]
        // i=1: push a, push a (nullable), push b        → [a, a, a, a, b]
        let values = vec![MappedValueType::I64(10), MappedValueType::I64(20)];
        let columns = vec![col("a", true), col("b", false)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 5);
    }

    #[test]
    fn expand_two_second_nullable() {
        // i=0: push a                                   → [a]
        // i=1: push a, push b, push b (nullable)        → [a, a, b, b]
        let values = vec![MappedValueType::I64(10), MappedValueType::I64(20)];
        let columns = vec![col("a", false), col("b", true)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 4);
    }

    #[test]
    fn expand_two_both_nullable() {
        // i=0: push a, push a (nullable)                              → [a, a]
        // i=1: push a, push a (nullable), push b, push b (nullable)   → [a, a, a, a, b, b]
        let values = vec![MappedValueType::I64(10), MappedValueType::I64(20)];
        let columns = vec![col("a", true), col("b", true)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 6);
    }

    #[test]
    fn expand_three_mixed_nullability() {
        // col0=non-null, col1=nullable, col2=non-null
        // i=0: push a                                            → [a]
        // i=1: push a; push b, push b (nullable)                 → [a, a, b, b]
        // i=2: push a; push b, push b (nullable); push c         → [a, a, b, b, a, b, b, c]
        let values = vec![
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ];
        let columns = vec![col("a", false), col("b", true), col("c", false)];
        let result = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(result.len(), 8);
    }

    // ── pt_nibble_serialize_bound (按占位符口径展开后序列化) ──

    #[test]
    fn serialize_bound_single_non_nullable() {
        let raw = serde_json::to_string(&vec![MappedValueType::I64(100)]).unwrap();
        let columns = vec![col("id", false)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        assert_eq!(result, b"100");
    }

    #[test]
    fn serialize_bound_single_nullable() {
        // nullable 展开：1 列 → 2 个 bind
        let raw = serde_json::to_string(&vec![MappedValueType::I64(100)]).unwrap();
        let columns = vec![col("id", true)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        assert_eq!(result, b"100,100");
    }

    #[test]
    fn serialize_bound_two_non_nullable() {
        let raw = serde_json::to_string(&vec![
            MappedValueType::I64(1),
            MappedValueType::Char("hello".to_string()),
        ])
        .unwrap();
        let columns = vec![col("a", false), col("b", false)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        // expand: [1, 1, "hello"] → serialize: "1,1,hello"
        assert_eq!(result, b"1,1,hello");
    }

    #[test]
    fn serialize_bound_with_null_value() {
        let raw = serde_json::to_string(&vec![MappedValueType::Null]).unwrap();
        let columns = vec![col("id", true)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        // expand nullable: [Null, Null] → serialize: "\\N,\\N"
        assert_eq!(result, b"\\N,\\N");
    }

    #[test]
    fn serialize_bound_char_with_comma() {
        let raw = serde_json::to_string(&vec![MappedValueType::Char("a,b".to_string())]).unwrap();
        let columns = vec![col("name", false)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        assert_eq!(result, b"a\\,b");
    }

    #[test]
    fn serialize_bound_mixed_types_and_nullability() {
        let raw = serde_json::to_string(&vec![
            MappedValueType::I64(5),
            MappedValueType::Char("x,y".to_string()),
        ])
        .unwrap();
        // col0=non-nullable, col1=nullable
        let columns = vec![col("a", false), col("b", true)];
        let result = pt_nibble_serialize_bound(&raw, &columns).unwrap();
        // expand: i=0 → [5]; i=1 → [5, "x,y", "x,y"] → total [5, 5, "x,y", "x,y"]
        // serialize: "5,5,x\,y,x\,y"
        assert_eq!(result, b"5,5,x\\,y,x\\,y");
    }

    // ── boundary 占位符契约：expanded 值个数 == WHERE 模板的 ? 数 ──

    fn count_placeholders(columns: &[ColumnInfo]) -> usize {
        // 模拟 generate_cmp_where 的三角展开占位符计数。
        // 行 i: 前 i 列等值（nullable=2, non-nullable=1）+ 第 i 列比较（nullable=2, non-nullable=1）。
        // 下方硬编码常数 6/9/12/8 已对照 pt generate_cmp_where 实跑结果验证。
        let n = columns.len();
        let mut total = 0;
        for i in 0..n {
            for j in 0..i {
                total += if columns[j].nullable { 2 } else { 1 };
            }
            total += if columns[i].nullable { 2 } else { 1 };
        }
        total
    }

    #[test]
    fn boundary_contract_single_non_nullable() {
        let columns = vec![col("id", false)];
        let values = vec![MappedValueType::I64(42)];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(expanded.len(), count_placeholders(&columns));
    }

    #[test]
    fn boundary_contract_single_nullable() {
        let columns = vec![col("id", true)];
        let values = vec![MappedValueType::I64(42)];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        assert_eq!(expanded.len(), count_placeholders(&columns));
    }

    #[test]
    fn boundary_contract_three_all_non_nullable() {
        let columns = vec![col("a", false), col("b", false), col("c", false)];
        let values = vec![
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        // 1 + (1+1) + (1+1+1) = 6
        assert_eq!(expanded.len(), count_placeholders(&columns));
        assert_eq!(expanded.len(), 6);
    }

    #[test]
    fn boundary_contract_three_only_a_nullable() {
        let columns = vec![col("a", true), col("b", false), col("c", false)];
        let values = vec![
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        // 2 + (2+1) + (2+1+1) = 9
        assert_eq!(expanded.len(), count_placeholders(&columns));
        assert_eq!(expanded.len(), 9);
    }

    #[test]
    fn boundary_contract_three_all_nullable() {
        let columns = vec![col("a", true), col("b", true), col("c", true)];
        let values = vec![
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        // 2 + (2+2) + (2+2+2) = 12
        assert_eq!(expanded.len(), count_placeholders(&columns));
        assert_eq!(expanded.len(), 12);
    }

    #[test]
    fn boundary_contract_three_only_b_nullable() {
        let columns = vec![col("a", false), col("b", true), col("c", false)];
        let values = vec![
            MappedValueType::I64(1),
            MappedValueType::I64(2),
            MappedValueType::I64(3),
        ];
        let expanded = pt_nibble_expand_binds(&values, &columns);
        // 1 + (1+2) + (1+2+1) = 8
        assert_eq!(expanded.len(), count_placeholders(&columns));
        assert_eq!(expanded.len(), 8);
    }
}
