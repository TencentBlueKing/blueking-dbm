use crate::checksum::sqls::{base_checksum_sql, nibble_where_clause, nibble_where_clause_ex};
use crate::plan::boundary::{bind_flat_query, extract_index_values};
use crate::{db, plan};
use anyhow::Result;
use sqlx::mysql::MySqlArguments;
use sqlx::pool::PoolConnection;
use sqlx::query::QueryAs;
use sqlx::{AssertSqlSafe, MySql};
use std::time::{Duration, Instant};
use tracing::{debug, instrument};

/// 执行 nibble 方式的 checksum
///
/// 如果 re_split 为 Some，表示 standby slave 执行耗时过长，需要将当前 chunk
/// 按行数再拆分成多个子页分别校验；为 None 则直接整块校验。
/// 返回 (行数, crc, 耗时)
#[instrument(skip_all, fields(db = p.db, tbl = p.tbl, chunk_no = p.chunk_no, re_split = re_split), ret, level = "debug")]
pub async fn nibble_table(
    conn: &mut PoolConnection<MySql>,
    p: &plan::ChunkPlanRecord,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
    re_split: Option<i128>,
) -> Result<(i64, u64, Duration)> {
    let start = Instant::now();
    let (cnt, crc, _): (i64, u64, _) = match re_split {
        Some(re_split) => {
            nibble_table_re_split(
                conn,
                p,
                table_column_names,
                nullable_column_names,
                checksum_best_index,
                re_split,
            )
            .await?
        }
        None => {
            nibble_table_single_chunk(
                conn,
                p,
                table_column_names,
                nullable_column_names,
                checksum_best_index,
            )
            .await?
        }
    };
    let elapsed = start.elapsed();
    Ok((cnt, crc, elapsed))
}

/// 将一个 nibble chunk 按 boundary 分段再校验，替代原来的 LIMIT/OFFSET 方案。
///
/// 整体流程：
/// 1. 用 boundary query 在 `[lower, upper]` 范围内找 `re_split - 1` 个中间分界点
///    （两端都闭：外层 chunk 的 upper 就是本块最后一行的值，下一块从它的下一行开始）
/// 2. 将原始 chunk 拆成 re_split 个子段，每段用 WHERE 范围扫描做聚合校验
/// 3. 各子段的 cnt 累加、crc 异或合并（BIT_XOR 满足结合律）
///
/// 相比旧的 LIMIT/OFFSET 方案：
/// - 去掉 COUNT(*) 预查询
/// - 去掉 OFFSET 跳行（O(N²) → O(N)）
/// - 去掉子查询嵌套
/// - 每个子段变成与 nibble_table_single_chunk 相同的直接聚合查询
#[instrument(skip_all, fields(db = p.db, tbl = p.tbl, chunk_no = p.chunk_no, re_split = re_split), ret, err, level = "debug")]
async fn nibble_table_re_split(
    conn: &mut PoolConnection<MySql>,
    p: &plan::ChunkPlanRecord,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
    re_split: i128,
) -> Result<(i64, u64, Duration)> {
    let start = Instant::now();

    let lower_values = parse_bound(&p.lower_bound)?;
    let upper_values = parse_bound(&p.upper_bound)?;

    // 1. 用 boundary query 在原 chunk 范围内找分界点
    let boundaries = find_sub_boundaries(
        conn,
        &p.db,
        &p.tbl,
        checksum_best_index,
        lower_values.as_deref(),
        upper_values.as_deref(),
        re_split,
        p.chunk_rows,
    )
    .await?;

    // 2. 构造子段范围列表: [(sub_lower, sub_upper, lower_exclusive), ...]
    let sub_ranges = build_sub_ranges(
        lower_values.as_deref(),
        upper_values.as_deref(),
        &boundaries,
    );

    let mut cnt: i64 = 0;
    let mut crc: u64 = 0;

    // 3. 逐段执行校验（每段等同于 nibble_table_single_chunk）
    for (sub_lower, sub_upper, lower_exclusive) in &sub_ranges {
        let sub_start = Instant::now();
        let checksum_sql = base_checksum_sql(
            &p.db,
            &p.tbl,
            &checksum_best_index.name,
            table_column_names,
            nullable_column_names,
        );
        let (checksum_sql, binds) = nibble_where_clause_ex(
            checksum_sql,
            checksum_best_index,
            *sub_lower,
            *sub_upper,
            *lower_exclusive,
        );

        let mut q = sqlx::query_as(AssertSqlSafe(checksum_sql));
        q = bind_flat(q, &binds);

        let (sub_cnt, sub_crc): (i64, u64) = q.fetch_one(&mut **conn).await?;
        cnt += sub_cnt;
        crc ^= sub_crc;
        debug!("sub chunk elapsed: {:?}", sub_start.elapsed());
    }

    Ok((cnt, crc, start.elapsed()))
}

/// 在 `[lower, upper)` 范围内找 `re_split - 1` 个分界点。
///
/// 采用逐步前进的方式：从 lower 出发，每次跳 step 行找到下一个分界点，
/// 类似外层 `query_next_boundary` 的做法。每次查询只走索引扫描（只读 pk 列），
/// 比旧方案中对全部列做 LIMIT/OFFSET 轻量得多。
///
/// `step` 由调用方提供的 `chunk_rows / re_split` 决定。
async fn find_sub_boundaries(
    conn: &mut PoolConnection<MySql>,
    db_name: &str,
    tbl: &str,
    best_index: &db::BestIndex,
    lower: Option<&[db::MappedValueType]>,
    upper: Option<&[db::MappedValueType]>,
    re_split: i128,
    chunk_rows: i64,
) -> Result<Vec<Vec<db::MappedValueType>>> {
    let mut boundaries = Vec::new();
    let step = (chunk_rows as i128 / re_split).max(1) as i64;
    if step <= 1 {
        return Ok(boundaries);
    }

    let limit_offset = step.saturating_sub(1);

    let mut current_lower = lower.map(|v| v.to_vec());

    for _ in 1..re_split {
        let base_sql = format!(
            "SELECT {} FROM `{}`.`{}` FORCE INDEX(`{}`)",
            best_index.quoted_columns_str(", "),
            db_name,
            tbl,
            best_index.name,
        );

        let rows = match &current_lower {
            None => {
                // 第一段从表头开始
                let sql = format!(
                    "{} ORDER BY {} LIMIT {}, 1",
                    base_sql,
                    best_index.order_by_str(", "),
                    limit_offset,
                );
                sqlx::query(AssertSqlSafe(sql))
                    .fetch_all(&mut **conn)
                    .await?
            }
            Some(lower_values) => {
                let (lower_clause, binds) = best_index.nibble_where_lower_clause(lower_values);
                // 加上 upper bound 约束，防止越过原 chunk 的边界
                let sql = if let Some(upper_vals) = upper {
                    let (upper_clause, _) = best_index.nibble_where_upper_clause(upper_vals);
                    format!(
                        "{} WHERE ({}) AND ({}) ORDER BY {} LIMIT {}, 1",
                        base_sql,
                        lower_clause,
                        upper_clause,
                        best_index.order_by_str(", "),
                        limit_offset,
                    )
                } else {
                    format!(
                        "{} WHERE {} ORDER BY {} LIMIT {}, 1",
                        base_sql,
                        lower_clause,
                        best_index.order_by_str(", "),
                        limit_offset,
                    )
                };
                let mut q = sqlx::query(AssertSqlSafe(sql));
                q = bind_flat_query(q, &binds);
                if let Some(upper_vals) = upper {
                    let (_, upper_binds) = best_index.nibble_where_upper_clause(upper_vals);
                    q = bind_flat_query(q, &upper_binds);
                }
                q.fetch_all(&mut **conn).await?
            }
        };

        if rows.is_empty() {
            break;
        }

        let row = rows.into_iter().next().unwrap();
        let values = extract_index_values(row, best_index)?;

        // 切点没有前进（step 退化为 1 时会出现），继续转只会产生重复切点和空段
        if current_lower.as_ref() == Some(&values) {
            break;
        }

        current_lower = Some(values.clone());
        boundaries.push(values);
    }

    Ok(boundaries)
}
/// 对单个 nibble chunk 直接执行校验（不拆分）
#[instrument(skip_all, fields(db = p.db, tbl = p.tbl, chunk_no = p.chunk_no), ret, err, level = "debug")]
async fn nibble_table_single_chunk(
    conn: &mut PoolConnection<MySql>,
    p: &plan::ChunkPlanRecord,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
) -> Result<(i64, u64, Duration)> {
    let start = Instant::now();
    let checksum_sql = base_checksum_sql(
        &p.db,
        &p.tbl,
        &checksum_best_index.name,
        table_column_names,
        nullable_column_names,
    );

    let lower_values = parse_bound(&p.lower_bound)?;
    let upper_values = parse_bound(&p.upper_bound)?;
    let (checksum_sql, binds) = nibble_where_clause(
        checksum_sql,
        checksum_best_index,
        lower_values.as_deref(),
        upper_values.as_deref(),
    );

    let mut q = sqlx::query_as(AssertSqlSafe(checksum_sql));
    q = bind_flat(q, &binds);

    let (cnt, crc): (i64, u64) = q.fetch_one(&mut **conn).await?;
    Ok((cnt, crc, start.elapsed()))
}

/// 反序列化 plan 记录中的 JSON bound 值
fn parse_bound(raw: &Option<String>) -> Result<Option<Vec<db::MappedValueType>>> {
    match raw {
        Some(s) => Ok(Some(serde_json::from_str(s)?)),
        None => Ok(None),
    }
}

/// 顺序绑定一组 MappedValueType 到查询占位符。
///
/// pt 兼容的 WHERE 模板对 nullable 列使用 `? IS NULL` 占位符，
/// 因此 bind 列表中可能包含 NULL 值，需要正确绑定。
fn bind_flat<'a, O>(
    mut q: QueryAs<'a, MySql, O, MySqlArguments>,
    values: &'a [db::MappedValueType],
) -> QueryAs<'a, MySql, O, MySqlArguments> {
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

/// 把 chunk 的 `[lower, upper]` 按中间分界点切成若干子段。
///
/// `boundaries = [b0, b1, ..., bn-1]` 为中间分界点，生成的子段为：
/// `[lower, b0]`、`(b0, b1]`、...、`(bn-1, upper]`
///
/// 返回 `(sub_lower, sub_upper, lower_exclusive)`：
/// - 首段从 original lower 开始，语义 `>=`（与原 chunk 起点一致）
/// - 其余段用 `>`，避免分界点那一行被前后两段重复计算
/// - 末段始终延伸到 original upper（闭区间）
fn build_sub_ranges<'a>(
    lower: Option<&'a [db::MappedValueType]>,
    upper: Option<&'a [db::MappedValueType]>,
    boundaries: &'a [Vec<db::MappedValueType>],
) -> Vec<(
    Option<&'a [db::MappedValueType]>,
    Option<&'a [db::MappedValueType]>,
    bool, // lower_exclusive: true = >, false = >=
)> {
    if boundaries.is_empty() {
        return vec![(lower, upper, false)];
    }

    let mut ranges = Vec::with_capacity(boundaries.len() + 1);
    // 首段: [original_lower, b0] — >= 语义
    ranges.push((lower, Some(boundaries[0].as_slice()), false));
    // 中间段: (b[i], b[i+1]] — > 语义
    for pair in boundaries.windows(2) {
        ranges.push((Some(pair[0].as_slice()), Some(pair[1].as_slice()), true));
    }
    // 末段: (b_last, original_upper] — > 语义
    ranges.push((Some(boundaries.last().unwrap().as_slice()), upper, true));
    ranges
}

#[cfg(test)]
mod tests {
    use super::build_sub_ranges;
    use crate::db::MappedValueType;

    fn v(n: i64) -> Vec<MappedValueType> {
        vec![MappedValueType::I64(n)]
    }

    #[test]
    fn no_boundaries_yields_single_range() {
        let lower = v(1);
        let upper = v(10);
        let boundaries: Vec<Vec<MappedValueType>> = vec![];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        assert_eq!(ranges.len(), 1);
        assert_eq!(ranges[0].0, Some(lower.as_slice()));
        assert_eq!(ranges[0].1, Some(upper.as_slice()));
        assert!(!ranges[0].2, "唯一一段必须用 >= 语义");
    }

    #[test]
    fn one_boundary_yields_two_ranges() {
        let lower = v(1);
        let upper = v(10);
        let boundaries = vec![v(5)];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        assert_eq!(ranges.len(), 2);
        assert_eq!(
            ranges[0],
            (
                Some(lower.as_slice()),
                Some(boundaries[0].as_slice()),
                false
            )
        );
        assert_eq!(
            ranges[1],
            (Some(boundaries[0].as_slice()), Some(upper.as_slice()), true)
        );
    }

    #[test]
    fn three_boundaries_yield_four_ranges() {
        let lower = v(1);
        let upper = v(10);
        let boundaries = vec![v(3), v(6), v(9)];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        assert_eq!(ranges.len(), 4);
        assert_eq!(
            ranges[0],
            (
                Some(lower.as_slice()),
                Some(boundaries[0].as_slice()),
                false
            )
        );
        assert_eq!(
            ranges[1],
            (
                Some(boundaries[0].as_slice()),
                Some(boundaries[1].as_slice()),
                true
            )
        );
        assert_eq!(
            ranges[2],
            (
                Some(boundaries[1].as_slice()),
                Some(boundaries[2].as_slice()),
                true
            )
        );
        assert_eq!(
            ranges[3],
            (Some(boundaries[2].as_slice()), Some(upper.as_slice()), true)
        );
    }

    #[test]
    fn ranges_are_contiguous_without_overlap() {
        let lower = v(1);
        let upper = v(10);
        let boundaries = vec![v(3), v(6), v(9)];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        for pair in ranges.windows(2) {
            // 上一段 upper 就是下一段 lower，配合 > 语义保证既不重复也不遗漏
            assert_eq!(pair[0].1, pair[1].0);
            assert!(pair[1].2, "非首段必须用 > 语义，否则分界点会被重复计算");
        }
    }

    #[test]
    fn only_first_range_includes_lower() {
        let lower = v(1);
        let upper = v(10);
        let boundaries = vec![v(3), v(6)];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        assert!(!ranges[0].2);
        assert!(ranges[1..].iter().all(|r| r.2));
    }

    #[test]
    fn missing_bounds_still_produce_ranges() {
        let boundaries = vec![v(5)];

        let ranges = build_sub_ranges(None, None, &boundaries);

        assert_eq!(ranges.len(), 2);
        assert_eq!(ranges[0].0, None, "无 lower 表示从表头开始");
        assert_eq!(ranges[1].1, None, "无 upper 表示直到表尾");
        assert!(!ranges[0].2);
        assert!(ranges[1].2);
    }

    #[test]
    fn fewer_boundaries_than_re_split_still_covers_whole_chunk() {
        // re_split=8 但扫描提前结束只找到 2 个分界点，仍须覆盖 [lower, upper]
        let lower = v(1);
        let upper = v(100);
        let boundaries = vec![v(30), v(60)];

        let ranges = build_sub_ranges(Some(&lower), Some(&upper), &boundaries);

        assert_eq!(ranges.len(), 3);
        assert_eq!(ranges[0].0, Some(lower.as_slice()));
        assert_eq!(ranges.last().unwrap().1, Some(upper.as_slice()));
    }
}
