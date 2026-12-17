mod best_index;
pub(crate) mod boundary;
mod init_chunk_iters;
mod model;
pub mod table_status;

pub use init_chunk_iters::{init_chunk_iters_by_filter, init_chunk_iters_by_table_map};
pub use model::{ChunkPlanRecord, ChunkStatus, SkipReason, TableChunkIter};

use crate::config;
use sqlx::sqlite::SqlitePoolOptions;
use sqlx::{AssertSqlSafe, Pool, Row, Sqlite};

/// 创建 SQLite pool（仅连接 + PRAGMA，不建表）。
///
/// SQLite 文件路径：`{workspace.db}/{workspace.chunk_iter_tbl}-{source.host}-{source.port}.db`
/// 带上 source 的 host+port，避免同机多实例共用同一个文件而互相锁表 / 串用 resume 进度。
pub async fn create_sqlite_pool() -> anyhow::Result<Pool<Sqlite>> {
    let cfg = config::CHECKSUM_CONFIG();
    let ws = &cfg.workspace;
    let dir = &ws.db;
    let tbl_name = &ws.chunk_iter_tbl;
    let db_path = format!(
        "{dir}/{tbl_name}-{}-{}.db",
        cfg.source.host.replace([':', '/', '\\'], "_"),
        cfg.source.port
    );

    std::fs::create_dir_all(dir)?;

    let pool = SqlitePoolOptions::new()
        .max_connections(4)
        .connect(&format!("sqlite:{db_path}?mode=rwc"))
        .await?;

    sqlx::query("PRAGMA journal_mode=WAL")
        .execute(&pool)
        .await?;
    sqlx::query("PRAGMA synchronous=NORMAL")
        .execute(&pool)
        .await?;
    sqlx::query("PRAGMA busy_timeout=5000")
        .execute(&pool)
        .await?;
    sqlx::query("PRAGMA temp_store=MEMORY")
        .execute(&pool)
        .await?;
    sqlx::query("PRAGMA mmap_size=67108864")
        .execute(&pool)
        .await?;
    sqlx::query("PRAGMA journal_size_limit=16777216")
        .execute(&pool)
        .await?;

    Ok(pool)
}

/// 检查 chunk_iter 表是否已存在于 SQLite 中。
pub async fn chunk_iter_table_exists(pool: &Pool<Sqlite>) -> anyhow::Result<bool> {
    let ws = &config::CHECKSUM_CONFIG().workspace;
    let row: (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?")
            .bind(&ws.chunk_iter_tbl)
            .fetch_one(pool)
            .await?;
    Ok(row.0 > 0)
}

/// 在 SQLite 中创建 chunk_iter 表。
pub async fn create_chunk_iter_table(pool: &Pool<Sqlite>) -> anyhow::Result<()> {
    let tbl_name = config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl.clone();
    create_chunk_iter_table_for(pool, &tbl_name).await
}

/// 建表的实际实现：表名显式传入，便于用内存库做单元测试。
async fn create_chunk_iter_table_for(pool: &Pool<Sqlite>, tbl_name: &str) -> anyhow::Result<()> {
    sqlx::query(AssertSqlSafe(format!(
        "CREATE TABLE IF NOT EXISTS \"{tbl_name}\" (
  db       TEXT NOT NULL,
  tbl      TEXT NOT NULL,
  chunk_no INTEGER NOT NULL DEFAULT 1,
  chunk_index TEXT NOT NULL,
  chunk_size  INTEGER NOT NULL,
  chunk_rows  INTEGER NOT NULL,
  current_bound TEXT,
  status   TEXT NOT NULL DEFAULT 'pending',
  skip_reason TEXT,
  remark   TEXT,
  index_order TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (db, tbl)
)"
    )))
    .execute(pool)
    .await?;
    Ok(())
}

/// 为已存在的 `chunk_iter` 表补齐后续版本新增的列。
///
/// `CREATE TABLE IF NOT EXISTS` 不会给已存在的表加列，升级后老文件的进度
/// 记录缺 `index_order` 时，SELECT 会直接报 `no such column`。
/// 补成空串是有意的：空串表示“这份进度的分块模式未知”，resume 时会拒绝续跑。
pub async fn ensure_chunk_iter_columns(pool: &Pool<Sqlite>) -> anyhow::Result<()> {
    let tbl_name = config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl.clone();
    ensure_chunk_iter_columns_for(pool, &tbl_name).await
}

async fn ensure_chunk_iter_columns_for(pool: &Pool<Sqlite>, tbl_name: &str) -> anyhow::Result<()> {
    let exists: (i64,) =
        sqlx::query_as("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?")
            .bind(tbl_name)
            .fetch_one(pool)
            .await?;
    if exists.0 == 0 {
        return Ok(());
    }

    let rows = sqlx::query(AssertSqlSafe(format!("PRAGMA table_info(\"{tbl_name}\")")))
        .fetch_all(pool)
        .await?;

    let has_index_order = rows.iter().any(|r| {
        r.try_get::<String, _>("name")
            .is_ok_and(|name| name == "index_order")
    });

    if !has_index_order {
        sqlx::query(AssertSqlSafe(format!(
            "ALTER TABLE \"{tbl_name}\" ADD COLUMN index_order TEXT NOT NULL DEFAULT ''"
        )))
        .execute(pool)
        .await?;
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use sqlx::sqlite::SqlitePoolOptions;

    async fn memory_pool() -> Pool<Sqlite> {
        SqlitePoolOptions::new()
            .max_connections(1)
            .connect("sqlite::memory:")
            .await
            .unwrap()
    }

    /// 老版本的建表语句（没有 index_order 列）
    const LEGACY_DDL: &str = "CREATE TABLE \"chunk_iter\" (
  db       TEXT NOT NULL,
  tbl      TEXT NOT NULL,
  chunk_no INTEGER NOT NULL DEFAULT 1,
  chunk_index TEXT NOT NULL,
  chunk_size  INTEGER NOT NULL,
  chunk_rows  INTEGER NOT NULL,
  current_bound TEXT,
  status   TEXT NOT NULL DEFAULT 'pending',
  skip_reason TEXT,
  remark   TEXT,
  PRIMARY KEY (db, tbl)
)";

    #[tokio::test]
    async fn legacy_table_gets_index_order_column() {
        let pool = memory_pool().await;
        sqlx::query(LEGACY_DDL).execute(&pool).await.unwrap();
        sqlx::query(
            "INSERT INTO \"chunk_iter\" (db, tbl, chunk_index, chunk_size, chunk_rows, status) \
             VALUES ('d', 't', 'PRIMARY', 1024, 100, 'pending')",
        )
        .execute(&pool)
        .await
        .unwrap();

        ensure_chunk_iter_columns_for(&pool, "chunk_iter")
            .await
            .unwrap();

        // 老数据必须补成空串（模式未知），不能补成 force_asc / native
        let rows: Vec<(String,)> = sqlx::query_as("SELECT index_order FROM \"chunk_iter\"")
            .fetch_all(&pool)
            .await
            .unwrap();
        assert_eq!(rows, vec![(String::new(),)]);
    }

    #[tokio::test]
    async fn existing_index_order_value_is_preserved() {
        let pool = memory_pool().await;
        create_chunk_iter_table_for(&pool, "chunk_iter")
            .await
            .unwrap();
        sqlx::query(
            "INSERT INTO \"chunk_iter\" (db, tbl, chunk_index, chunk_size, chunk_rows, status, index_order) \
             VALUES ('d', 't', 'PRIMARY', 1024, 100, 'doing', 'native')",
        )
        .execute(&pool)
        .await
        .unwrap();

        ensure_chunk_iter_columns_for(&pool, "chunk_iter")
            .await
            .unwrap();

        let (v,): (String,) = sqlx::query_as("SELECT index_order FROM \"chunk_iter\"")
            .fetch_one(&pool)
            .await
            .unwrap();
        assert_eq!(v, "native");
    }

    #[tokio::test]
    async fn missing_table_is_noop() {
        let pool = memory_pool().await;
        ensure_chunk_iter_columns_for(&pool, "chunk_iter")
            .await
            .unwrap();
    }
}
