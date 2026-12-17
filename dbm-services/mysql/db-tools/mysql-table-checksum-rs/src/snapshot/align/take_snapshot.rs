//! 一致性快照的获取：一份实现，唯一的版本相关语句是 source 侧的位点查询。
//!
//! 顺序固定为 `FTWRL` → （source 额外读位点）→ `START TRANSACTION WITH CONSISTENT SNAPSHOT`
//! → `UNLOCK TABLES`。事务必须先开，锁后解，否则快照边界对不上。

use crate::config;
use crate::db;
use anyhow::Result;
use sqlx::{AssertSqlSafe, Row};
use tracing::instrument;

/// source 侧：锁住写入，读到位点，开一致性快照，再解锁。
#[instrument(skip(wc), fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn source(wc: &mut db::WrapConn) -> Result<(String, u64)> {
    lock_tables(wc).await?;

    // 本流程里唯一和版本相关的语句就是这一句位点查询：5.7 与 8.0 都只有
    // `SHOW MASTER STATUS` 可用，替代它的 `SHOW BINARY LOG STATUS` 是 8.2.0 才引入的
    // 语法，在 8.0.x 上会报 1064。将来真要支持 8.2+，分支只加在这里，其余流程不动。
    let status = sqlx::raw_sql("SHOW MASTER STATUS")
        .fetch_one(&mut *wc.conn)
        .await?;
    let log_file = status.get::<String, _>(0);
    let log_pos = status.get::<u64, _>(1);

    open_consistent_snapshot(wc).await?;
    unlock_tables(wc).await?;
    Ok((log_file, log_pos))
}

/// target 侧：锁住写入，开一致性快照，再解锁。位点在追位点阶段已经确定。
#[instrument(skip(wc), fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn target(wc: &mut db::WrapConn) -> Result<()> {
    lock_tables(wc).await?;
    open_consistent_snapshot(wc).await?;
    unlock_tables(wc).await?;
    Ok(())
}

async fn lock_tables(wc: &mut db::WrapConn) -> Result<()> {
    let sql = format!(
        "SET SESSION lock_wait_timeout = {}",
        config::CHECKSUM_CONFIG()
            .align_snapshot
            .lock_wait_timeout
            .as_secs()
    );
    sqlx::raw_sql(AssertSqlSafe(sql))
        .execute(&mut *wc.conn)
        .await?;
    sqlx::raw_sql("FLUSH TABLES WITH READ LOCK")
        .execute(&mut *wc.conn)
        .await?;
    Ok(())
}

async fn open_consistent_snapshot(wc: &mut db::WrapConn) -> Result<()> {
    sqlx::raw_sql("START TRANSACTION WITH CONSISTENT SNAPSHOT")
        .execute(&mut *wc.conn)
        .await?;
    Ok(())
}

async fn unlock_tables(wc: &mut db::WrapConn) -> Result<()> {
    sqlx::raw_sql("UNLOCK TABLES")
        .execute(&mut *wc.conn)
        .await?;
    Ok(())
}
