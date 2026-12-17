use crate::db;
use anyhow::Result;
use sqlparser::ast::DataType;
use sqlx::mysql::{MySqlArguments, MySqlRow};
use sqlx::query::Query;
use sqlx::{AssertSqlSafe, MySql, Row};

pub fn bind_flat_query<'a>(
    mut q: Query<'a, MySql, MySqlArguments>,
    values: &[db::MappedValueType],
) -> Query<'a, MySql, MySqlArguments> {
    for v in values {
        match v {
            db::MappedValueType::I64(v) => q = q.bind(*v),
            db::MappedValueType::U64(v) => q = q.bind(*v),
            db::MappedValueType::F64(v) => q = q.bind(*v),
            db::MappedValueType::Char(v) => q = q.bind(v.clone()),
            db::MappedValueType::Binary(v) => q = q.bind(v.clone()),
            // MySQL binary protocol 中 NULL 不区分列类型，i64 只是占位泛型
            db::MappedValueType::Null => q = q.bind(None::<i64>),
        }
    }
    q
}

/// 查询下一个 chunk 的 upper boundary 和 next_lower boundary。
///
/// 统一了 nibble_plan 中"第一个 chunk（无 WHERE）"和"后续 chunk（有 WHERE >= lower）"两段逻辑。
/// 返回 `(upper_values, next_lower_values)`：
/// - 两个都是 None → 表行数 ≤ chunk_rows，整表一个 chunk
/// - upper 有值、next_lower 为 None → 这是最后一个 chunk
/// - 两个都有值 → 还有后续 chunk
pub async fn query_next_boundary(
    pool: &sqlx::Pool<MySql>,
    db: &str,
    tbl: &str,
    best_index: &db::BestIndex,
    chunk_rows: i64,
    current_bound: Option<&[db::MappedValueType]>,
) -> Result<(
    Option<Vec<db::MappedValueType>>,
    Option<Vec<db::MappedValueType>>,
)> {
    let limit_offset = chunk_rows.saturating_sub(1);

    let rows = match current_bound {
        None => {
            sqlx::query(AssertSqlSafe(format!(
                "SELECT {} FROM `{}`.`{}` FORCE INDEX(`{}`) ORDER BY {} LIMIT {}, 2",
                best_index.quoted_columns_str(", "),
                db,
                tbl,
                best_index.name,
                best_index.order_by_str(", "),
                limit_offset,
            )))
            .fetch_all(pool)
            .await?
        }
        Some(lower_values) => {
            let base_sql = format!(
                "SELECT {} FROM `{}`.`{}` FORCE INDEX(`{}`)",
                best_index.quoted_columns_str(", "),
                db,
                tbl,
                best_index.name,
            );
            let (lower_clause, binds) = best_index.nibble_where_lower_clause(lower_values);
            let sql = format!(
                "{} WHERE {} ORDER BY {} LIMIT {}, 2",
                base_sql,
                lower_clause,
                best_index.order_by_str(", "),
                limit_offset,
            );
            let mut q = sqlx::query(AssertSqlSafe(sql));
            q = bind_flat_query(q, &binds);
            q.fetch_all(pool).await?
        }
    };

    if rows.is_empty() {
        return Ok((None, None));
    }

    let mut rows = rows;
    let next_lower_row = if rows.len() > 1 {
        Some(rows.remove(1))
    } else {
        None
    };
    let upper_row = rows.remove(0);
    let upper_values = extract_index_values(upper_row, best_index)?;
    let next_lower_values = next_lower_row
        .map(|r| extract_index_values(r, best_index))
        .transpose()?;

    Ok((Some(upper_values), next_lower_values))
}

/// 按索引列的 DataType 用对应的 Rust 类型从 MySqlRow 中读取值。
///
/// sqlx binary protocol 的 decode 端会检查列类型：
/// - row.get::<String>() 在 INT 列上会 panic
/// - row.get::<i64>() 在 VARCHAR 列上会 panic
///
/// 因此必须根据 DataType 分发到正确的 get::<T>() 调用。
pub fn extract_index_values(
    row: MySqlRow,
    index_info: &db::BestIndex,
) -> Result<Vec<db::MappedValueType>> {
    let mut res: Vec<db::MappedValueType> = vec![];

    for i in 0..index_info.columns.len() {
        let dt = db::SupportedDataType::try_from(index_info.columns[i].data_type.clone())?.0;
        match dt {
            // signed int → i64
            DataType::TinyInt(_)
            | DataType::SmallInt(_)
            | DataType::MediumInt(_)
            | DataType::Int(_)
            | DataType::Integer(_)
            | DataType::BigInt(_) => match row.get::<Option<i64>, _>(i) {
                Some(v) => res.push(db::MappedValueType::I64(v)),
                None => res.push(db::MappedValueType::Null),
            },

            // unsigned int → u64
            DataType::TinyIntUnsigned(_)
            | DataType::SmallIntUnsigned(_)
            | DataType::MediumIntUnsigned(_)
            | DataType::IntUnsigned(_)
            | DataType::IntegerUnsigned(_)
            | DataType::BigIntUnsigned(_) => match row.get::<Option<u64>, _>(i) {
                Some(v) => res.push(db::MappedValueType::U64(v)),
                None => res.push(db::MappedValueType::Null),
            },

            // float/double → f64
            DataType::Float(_)
            | DataType::FloatUnsigned(_)
            | DataType::Double(_)
            | DataType::DoubleUnsigned(_) => match row.get::<Option<f64>, _>(i) {
                Some(v) => res.push(db::MappedValueType::F64(v)),
                None => res.push(db::MappedValueType::Null),
            },

            // decimal/string/datetime → String
            DataType::Decimal(_)
            | DataType::DecimalUnsigned(_)
            | DataType::Dec(_)
            | DataType::DecUnsigned(_)
            | DataType::Numeric(_)
            | DataType::Char(_)
            | DataType::Varchar(_)
            | DataType::Enum(_, _)
            | DataType::Date
            | DataType::Time(_, _)
            | DataType::Datetime(_)
            | DataType::Timestamp(_, _) => match row.get::<Option<String>, _>(i) {
                Some(v) => res.push(db::MappedValueType::Char(v)),
                None => res.push(db::MappedValueType::Null),
            },

            // binary → Vec<u8>
            DataType::Binary(_) | DataType::Varbinary(_) => {
                match row.get::<Option<Vec<u8>>, _>(i) {
                    Some(v) => res.push(db::MappedValueType::Binary(v)),
                    None => res.push(db::MappedValueType::Null),
                }
            }
            _ => unreachable!(),
        };
    }

    Ok(res)
}
