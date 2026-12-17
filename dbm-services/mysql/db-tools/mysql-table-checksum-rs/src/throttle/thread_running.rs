use crate::{config, db};
use anyhow::Result;
use sqlx::AssertSqlSafe;
use tracing::instrument;

#[instrument(skip_all, fields(host = %wp.host, port = wp.port), ret(level = "debug"), err)]
pub async fn is_thread_running_overloaded(wp: &db::WrapPool) -> Result<bool> {
    Ok(
        query_thread_running(wp).await?
            >= config::CHECKSUM_CONFIG().throttle.metrics.thread_running,
    )
}

#[instrument(skip_all, fields(host = %wp.host, port = wp.port), ret(level = "debug"), err)]
async fn query_thread_running(wp: &db::WrapPool) -> Result<u64> {
    let (_, value): (String, String) =
        sqlx::query_as(AssertSqlSafe("SHOW GLOBAL STATUS LIKE 'Threads_running'"))
            .fetch_one(&wp.pool)
            .await?;

    Ok(value.parse()?)
}
