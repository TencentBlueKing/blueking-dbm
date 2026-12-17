use crate::config::TableMap;
use crate::config::model::ChecksumConfig;
use sqlx::{Pool, Sqlite};
use std::sync::OnceLock;

static STATIC_CHECKSUM_CONFIG: OnceLock<ChecksumConfig> = OnceLock::new();

static STATIC_TABLE_MAP: OnceLock<TableMap> = OnceLock::new();

static STATIC_SQLITE_POOL: OnceLock<Pool<Sqlite>> = OnceLock::new();

pub fn init_static_config(cfg: ChecksumConfig) -> anyhow::Result<()> {
    STATIC_CHECKSUM_CONFIG
        .set(cfg)
        .map_err(|e| anyhow::anyhow!("set static CONFIG failed: {e:?}"))?;

    Ok(())
}

pub fn init_static_table_map(table_map: TableMap) -> anyhow::Result<()> {
    STATIC_TABLE_MAP
        .set(table_map)
        .map_err(|e| anyhow::anyhow!("set static TABLE_MAP failed: {e:?}"))?;
    Ok(())
}

#[allow(non_snake_case)]
pub fn CHECKSUM_CONFIG() -> &'static ChecksumConfig {
    STATIC_CHECKSUM_CONFIG
        .get()
        .expect("checksum config not initialized")
}

#[allow(non_snake_case)]
pub fn TABLE_MAP() -> &'static TableMap {
    STATIC_TABLE_MAP.get().expect("table map not initialized")
}

pub fn init_static_sqlite_pool(pool: Pool<Sqlite>) -> anyhow::Result<()> {
    STATIC_SQLITE_POOL
        .set(pool)
        .map_err(|_| anyhow::anyhow!("sqlite pool already initialized"))?;
    Ok(())
}

#[allow(non_snake_case)]
pub fn SQLITE_POOL() -> &'static Pool<Sqlite> {
    STATIC_SQLITE_POOL
        .get()
        .expect("sqlite pool not initialized")
}
