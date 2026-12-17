use crate::{config, db};
use anyhow::Result;
use sqlx::pool::PoolConnection;
use sqlx::{MySql, Row};
use tracing::warn;

/// 对单个 target 连接检查 schema 是否与 source 一致。
///
/// 检查项：
/// 1. 表是否存在
/// 2. 列名和顺序是否一致（隐含数量一致）
/// 3. plan 使用的索引是否存在且列一致
///
/// 返回 `Result<bool>`：
/// - `Ok(true)` — schema 一致
/// - `Ok(false)` — schema 不一致（表不存在、列不匹配、索引不匹配）
/// - `Err` — 基础设施错误（连接断开等），由调用方决定处理方式
pub async fn verify_schema(
    conn: &mut PoolConnection<MySql>,
    source_columns: &[String],
    best_index: &db::BestIndex,

    db: &str,
    tbl: &str,
) -> Result<bool> {
    let source_index_columns: Vec<&str> =
        best_index.columns.iter().map(|c| c.name.as_str()).collect();

    let (target_db, target_tbl) = resolve_target(db, tbl);

    check_one(
        conn,
        source_columns,
        &source_index_columns,
        &best_index.name,
        &target_db,
        &target_tbl,
    )
    .await
}

fn resolve_target(db: &str, tbl: &str) -> (String, String) {
    if config::TABLE_MAP().is_active() {
        if let Some((m_db, m_tbl)) = config::TABLE_MAP().resolve(db, tbl) {
            return (m_db, m_tbl);
        }
    }
    (db.to_string(), tbl.to_string())
}

async fn check_one(
    conn: &mut PoolConnection<MySql>,
    source_columns: &[String],
    source_index_columns: &[&str],
    index_name: &str,
    db: &str,
    tbl: &str,
) -> Result<bool> {
    // 1. 表是否存在
    let exists = sqlx::query(
        "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ? LIMIT 1",
    )
    .bind(db)
    .bind(tbl)
    .fetch_optional(&mut **conn)
    .await?;

    if exists.is_none() {
        warn!("table `{}`.`{}` not found on target", db, tbl);
        return Ok(false);
    }

    // 2 & 3. 列名和顺序一致（隐含数量一致）
    let rows = sqlx::query(
        "SELECT COLUMN_NAME FROM information_schema.columns WHERE table_schema = ? AND table_name = ? ORDER BY ORDINAL_POSITION",
    )
    .bind(db)
    .bind(tbl)
    .fetch_all(&mut **conn)
    .await?;

    let target_columns: Vec<String> = rows.iter().map(|r| r.get(0)).collect();

    if source_columns != &target_columns {
        warn!(
            "column mismatch on `{}`.`{}`: source={:?}, target={:?}",
            db, tbl, source_columns, target_columns
        );
        return Ok(false);
    }

    // 4. plan 使用的索引存在且列一致
    let index_rows = sqlx::query(
        "SELECT COLUMN_NAME FROM information_schema.statistics WHERE table_schema = ? AND table_name = ? AND index_name = ? ORDER BY SEQ_IN_INDEX",
    )
    .bind(db)
    .bind(tbl)
    .bind(index_name)
    .fetch_all(&mut **conn)
    .await?;

    if index_rows.is_empty() {
        warn!("index '{}' not found on `{}`.`{}`", index_name, db, tbl);
        return Ok(false);
    }

    let target_index_columns: Vec<String> = index_rows.iter().map(|r| r.get(0)).collect();
    let target_index_col_refs: Vec<&str> =
        target_index_columns.iter().map(|s| s.as_str()).collect();

    if source_index_columns != &target_index_col_refs[..] {
        warn!(
            "index '{}' column mismatch on `{}`.`{}`: source={:?}, target={:?}",
            index_name, db, tbl, source_index_columns, target_index_columns
        );
        return Ok(false);
    }

    Ok(true)
}
