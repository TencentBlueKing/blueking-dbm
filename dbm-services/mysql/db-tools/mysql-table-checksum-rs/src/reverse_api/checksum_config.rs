use super::get;
use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

/// 反向接口 `mysql/checksum_config/` 返回的单实例配置。
#[derive(Deserialize, Serialize, Debug, Clone)]
pub struct ChecksumConfig {
    pub bk_biz_id: i64,
    pub ip: String,
    pub port: u64,
    pub role: String,
    pub cluster_id: i64,
    pub immute_domain: String,
    pub db_module_id: i64,
    #[serde(default)]
    pub schedule: String,
    #[serde(default)]
    pub api_url: String,
    pub user: String,
    pub password: String,
    #[serde(default)]
    pub enable: bool,
    #[serde(default)]
    pub filter: ChecksumFilterConfig,
    #[serde(rename = "run-time", default)]
    pub runtime: String,
    #[serde(default)]
    pub pt_checksum_args: HashMap<String, String>,
    #[serde(default)]
    pub pt_checksum_switches: Vec<String>,
    #[serde(default)]
    pub checksum_version: String,
}

#[derive(Deserialize, Serialize, Debug, Clone, Default)]
pub struct ChecksumFilterConfig {
    #[serde(default)]
    pub databases: Vec<String>,
    #[serde(default)]
    pub ignore_databases: Vec<String>,
    #[serde(default)]
    pub tables: Vec<String>,
    #[serde(default)]
    pub ignore_tables: Vec<String>,
    #[serde(default)]
    pub databases_regex: Vec<String>,
    #[serde(default)]
    pub ignore_databases_regex: Vec<String>,
    #[serde(default)]
    pub tables_regex: Vec<String>,
    #[serde(default)]
    pub ignore_tables_regex: Vec<String>,
}

pub async fn checksum_config(
    bk_cloud_id: u64,
    nginx_addrs: &[String],
    ports: &[u64],
) -> Result<Vec<ChecksumConfig>> {
    let v: Vec<ChecksumConfig> =
        get(bk_cloud_id, nginx_addrs, "mysql/checksum_config", ports).await?;
    if v.is_empty() {
        anyhow::bail!("no checksum config");
    }
    Ok(v)
}
