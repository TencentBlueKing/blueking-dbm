use crate::cancel::cancel_token;
use crate::checksum::result::write_table_skipped;
use crate::plan::best_index::find_best_index;
use crate::plan::model::TableChunkIter;
use crate::plan::{ChunkStatus, SkipReason};
use crate::{config, db};
use anyhow::Result;
use sqlx::Row;
use tracing::{info, instrument};

pub async fn init_chunk_iters_by_table_map(
    wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    for db in db::show_databases(&wp.pool).await? {
        if config::TABLE_MAP().contains_db(&db) {
            for ft in db::show_full_tables_from(&wp.pool, &db)
                .await?
                .iter()
                .filter(|x| x.table_type == "BASE TABLE")
            {
                if config::TABLE_MAP().resolve(&db, &ft.name).is_some() {
                    init_table_chunk_iter(
                        wp,
                        target_wps,
                        &db,
                        &ft.name,
                        config::CHECKSUM_CONFIG().chunk_size as i64,
                    )
                    .await?;
                }
            }
        }
    }
    Ok(())
}

pub async fn init_chunk_iters_by_filter(
    wp: &db::WrapPool,
    filter: &config::Filter,
    target_wps: &[&db::WrapPool],
) -> Result<()> {
    for db in db::show_databases(&wp.pool).await? {
        if filter.db_allowed(&db) {
            for ft in db::show_full_tables_from(&wp.pool, &db)
                .await?
                .iter()
                .filter(|x| x.table_type == "BASE TABLE" && filter.table_allowed(&db, &x.name))
            {
                init_table_chunk_iter(
                    wp,
                    target_wps,
                    &db,
                    &ft.name,
                    config::CHECKSUM_CONFIG().chunk_size as i64,
                )
                .await?;
            }
        }
    }
    Ok(())
}

async fn init_table_chunk_iter(
    wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
    db: &str,
    tbl: &str,
    chunk_size: i64,
) -> Result<()> {
    if cancel_token().is_cancelled() {
        return Ok(());
    }

    let Some(status) = crate::plan::table_status::fetch_table_status(wp, db, tbl).await? else {
        skip_table(
            wp,
            target_wps,
            db,
            tbl,
            SkipReason::NoTableStatus,
            "SHOW TABLE STATUS returned no matching row",
        )
        .await?;
        return Ok(());
    };

    let engine: Option<String> = status.try_get("Engine").ok();
    match &engine {
        Some(e) if e.eq_ignore_ascii_case("innodb") => {}
        Some(e) => {
            skip_table(
                wp,
                target_wps,
                db,
                tbl,
                SkipReason::UnsupportedEngine,
                &format!("engine is {e}, only InnoDB supported"),
            )
            .await?;
            return Ok(());
        }
        None => {
            skip_table(
                wp,
                target_wps,
                db,
                tbl,
                SkipReason::UnsupportedEngine,
                "engine is NULL (VIEW?), skip",
            )
            .await?;
            return Ok(());
        }
    }

    let avg_row_len: u64 = status.get("Avg_row_length");
    let chunk_rows =
        crate::plan::table_status::calculate_chunk_rows(avg_row_len as i64, chunk_size);

    let best_index = find_best_index(wp, db, tbl).await?;
    let Some(best_index) = best_index else {
        skip_table(
            wp,
            target_wps,
            db,
            tbl,
            SkipReason::NoSuitableIndex,
            "can not find PRIMARY KEY or Unique Key",
        )
        .await?;
        return Ok(());
    };

    let tci = TableChunkIter {
        db: db.to_string(),
        tbl: tbl.to_string(),
        chunk_no: 1,
        chunk_index: best_index.name,
        chunk_size,
        chunk_rows,
        current_bound: None,
        status: ChunkStatus::Pending,
        skip_reason: None,
        remark: None,
        index_order: config::CHECKSUM_CONFIG().index_order.to_string(),
    };
    tci.insert(config::SQLITE_POOL()).await
}

#[instrument(skip_all, fields(host = %wp.host, port = wp.port), ret(level = "debug"), err)]
async fn skip_table(
    wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
    db: &str,
    tbl: &str,
    skip_reason: SkipReason,
    remark: &str,
) -> Result<()> {
    write_table_skipped(&wp.pool, db, tbl, &skip_reason).await?;
    for tp in target_wps {
        write_table_skipped(&tp.pool, db, tbl, &skip_reason).await?;
    }
    let tci = TableChunkIter {
        db: db.to_string(),
        tbl: tbl.to_string(),
        chunk_no: 1,
        chunk_index: "".to_string(),
        chunk_size: 0,
        chunk_rows: 0,
        current_bound: None,
        status: ChunkStatus::Skip,
        skip_reason: Some(skip_reason),
        remark: Some(remark.to_string()),
        index_order: config::CHECKSUM_CONFIG().index_order.to_string(),
    };
    tci.insert(config::SQLITE_POOL()).await?;
    info!("`{db}`.`{tbl}` {remark}, skip");
    Ok(())
}
