use anyhow::Result;
use mysql_table_checksum_rs::{config, db};
use sqlx::AssertSqlSafe;

#[tokio::main]
async fn main() -> Result<()> {
    let username = std::env::var("MYSQL_USER").unwrap_or_else(|_| "checksum_user".to_string());
    let password = std::env::var("MYSQL_PASSWORD").unwrap_or_default();
    let wp = db::WrapPool::new_source(
        &config::model::Address {
            host: "192.168.76.61".to_string(),
            port: 20000,
        },
        &username,
        &password,
    )
    .await?;

    let (_name, value): (String, String) =
        sqlx::query_as(AssertSqlSafe("SHOW GLOBAL STATUS LIKE 'Threads_running'"))
            .fetch_one(&wp.pool)
            .await?;
    println!("value: {}", value.parse::<u64>()?);
    Ok(())
}
