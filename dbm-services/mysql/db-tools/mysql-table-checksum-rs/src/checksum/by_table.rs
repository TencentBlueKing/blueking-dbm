use crate::checksum::report::SKIPPED_COUNT;
use crate::checksum::result::write_table_skipped;
use crate::checksum::verify::verify_schema;
use crate::checksum::workers::run_workers;
use crate::{config, db, plan};
use anyhow::Result;
use sqlparser::ast::{CreateTable, TableConstraint};
use sqlx::AssertSqlSafe;
use std::sync::atomic::Ordering;
use tracing::{info, instrument, warn};

/// 对单张表执行主备校验。
///
/// 流程：
/// 1. 从 source 获取表结构（CREATE TABLE）和待执行的 chunk plan
/// 2. 重建 BestIndex（索引列名和类型），用于构造 WHERE 子句
/// 3. 拆分 lead / others，分别做 schema 校验
/// 4. lead 不通过时从 others 中选一个替补；全不通过则跳过该表
/// 5. 启动并发 worker 执行校验
/// 6. 返回所有连接，顺序与传入时一致（保证 targets[0] 始终是首选 lead）
#[instrument(skip_all, fields(db = db, tbl = tbl), ret(level = "debug"))]
pub async fn checksum_tbl(
    source_wc: &mut db::WrapConn,
    lead_target_wc: &mut db::WrapConn,
    other_target_wcs: &mut [db::WrapConn],
    db: &str,
    tbl: &str,
) -> Result<()> {
    let ct = db::parse_create_table(&mut *source_wc.conn, db, tbl).await?;
    let table_column_names: Vec<String> = ct.columns.iter().map(|x| x.name.value.clone()).collect();

    let column_infos = db::table_column_infos_from(&ct);
    let nullable_column_names: Vec<String> = table_column_names
        .iter()
        .filter(|name| column_infos.get(*name).is_some_and(|t| t.nullable))
        .cloned()
        .collect();

    let (checksum_best_index, chunk_rows) = rebuild_checksum_index(db, tbl, &ct).await?;
    let started_at = std::time::Instant::now();
    info!(
        "`{db}`.`{tbl}` start: index={}, ~{chunk_rows} rows/chunk",
        checksum_best_index.name
    );

    let mut verified_other_target_wcs = vec![];
    for wc in other_target_wcs.iter_mut() {
        if verify_schema(
            &mut wc.conn,
            &table_column_names,
            &checksum_best_index,
            db,
            tbl,
        )
        .await?
        {
            verified_other_target_wcs.push(wc)
        } else {
            warn!(
                "`{db}`.`{tbl}` schema not match between source {}:{} and target {}:{}",
                source_wc.host, source_wc.port, wc.host, wc.port
            );
            write_table_skipped(&wc.pool, db, tbl, &plan::SkipReason::SchemaMismatch).await?;
        }
    }

    if verify_schema(
        &mut lead_target_wc.conn,
        &table_column_names,
        &checksum_best_index,
        db,
        tbl,
    )
    .await?
    {
        run_workers(
            source_wc,
            lead_target_wc,
            &mut verified_other_target_wcs,
            db,
            tbl,
            &table_column_names,
            &nullable_column_names,
            &checksum_best_index,
        )
        .await?
    } else {
        warn!(
            "`{db}`.`{tbl}` schema not match between source {}:{} and leader {}:{}",
            source_wc.host, source_wc.port, lead_target_wc.host, lead_target_wc.port
        );
        write_table_skipped(
            &lead_target_wc.pool,
            db,
            tbl,
            &plan::SkipReason::SchemaMismatch,
        )
        .await?;
        if verified_other_target_wcs.is_empty() {
            update_table_plan(
                db,
                tbl,
                plan::ChunkStatus::Skip,
                plan::SkipReason::SchemaMismatch,
                &format!(
                    "schema not match between source {}:{} and leader {}:{}",
                    source_wc.host, source_wc.port, lead_target_wc.host, lead_target_wc.port
                ),
            )
            .await?;
            return Ok(());
        }

        run_workers(
            source_wc,
            verified_other_target_wcs.pop().unwrap(),
            &mut verified_other_target_wcs,
            db,
            tbl,
            &table_column_names,
            &nullable_column_names,
            &checksum_best_index,
        )
        .await?
    }

    info!(
        "`{db}`.`{tbl}` done in {:.1}s",
        started_at.elapsed().as_secs_f64()
    );
    Ok(())
}

/// 返回 `(最佳索引, 单 chunk 目标行数)`。
///
/// `chunk_rows` 只用于日志里给出「一张表大概切成多少块」的量级感。
async fn rebuild_checksum_index(
    db: &str,
    tbl: &str,
    ct: &CreateTable,
) -> Result<(db::BestIndex, i64)> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    let sample_plan_record: plan::TableChunkIter = sqlx::query_as(AssertSqlSafe(format!(
        "SELECT db, tbl, chunk_no, chunk_index, chunk_size, chunk_rows, current_bound, status, skip_reason, remark, index_order \
         FROM \"{tbl_name}\" WHERE status IN (?, ?) AND db = ? AND tbl = ? ORDER BY chunk_no LIMIT 1"
    )))
        .bind(plan::ChunkStatus::Doing)
        .bind(plan::ChunkStatus::Pending)
        .bind(db)
        .bind(tbl)
        .fetch_one(config::SQLITE_POOL())
        .await?;

    let mut best_index = match db::table_index_by_name(ct, &sample_plan_record.chunk_index)? {
        TableConstraint::PrimaryKey(pk) => db::BestIndex::from_pk(ct, pk)?,
        TableConstraint::Unique(uc) => db::BestIndex::from_uc(ct, uc)?,
        _ => unreachable!(),
    };

    // force_asc：把方向抹平，边界一律按值升序生成，产物与 pt-table-checksum 一致。
    // native：保留索引真实方向，结果表 chunk_index 会带 `:native` 后缀。
    //
    // resume 时 `ensure_chunk_iters` 已校验进度记录的模式与本次配置一致，
    // 因此这里直接用当前配置即可。
    if config::CHECKSUM_CONFIG().index_order == config::IndexOrder::ForceAsc {
        // 全 DESC 索引可以反向扫描，仍然免 filesort；只有混合方向才真的要排序
        let desc_count = best_index.descs.iter().filter(|desc| **desc).count();
        let mixed_direction = desc_count > 0 && desc_count < best_index.descs.len();
        if mixed_direction {
            warn!(
                "`{db}`.`{tbl}`: index `{}` mixes ASC and DESC columns; \
                 force_asc ordering cannot use its physical order, boundary queries will fall back to filesort",
                best_index.name
            );
        }
        best_index.force_asc();
    }

    Ok((best_index, sample_plan_record.chunk_rows))
}

pub async fn update_table_plan(
    db: &str,
    tbl: &str,
    status: plan::ChunkStatus,
    skip_reason: plan::SkipReason,
    remark: &str,
) -> Result<()> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    // pending 与 doing 都要能改：跑了一部分 chunk 的表在 resume 后是 doing
    // （见 TableChunkIter::advance），只匹配 pending 会让 skip 落不到库上，
    // 下一轮 resume 继续选中它，形成原地重试。
    let r = sqlx::query(AssertSqlSafe(format!(
        "UPDATE \"{tbl_name}\" SET status = ?, skip_reason = ?, remark = ? \
         WHERE db = ? AND tbl = ? AND status IN (?, ?)"
    )))
    .bind(&status)
    .bind(&skip_reason)
    .bind(remark)
    .bind(db)
    .bind(tbl)
    .bind(plan::ChunkStatus::Doing)
    .bind(plan::ChunkStatus::Pending)
    .execute(config::SQLITE_POOL())
    .await?;

    SKIPPED_COUNT.fetch_add(r.rows_affected(), Ordering::Relaxed);
    Ok(())
}
