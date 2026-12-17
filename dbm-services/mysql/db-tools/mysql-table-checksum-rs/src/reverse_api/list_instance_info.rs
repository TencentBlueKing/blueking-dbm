use super::get;
use anyhow::Result;
use serde::{Deserialize, Serialize};

/// 反向接口 `mysql/list_instance_info/` 返回的实例信息。
///
/// 存储实例与代理实例字段有差异：存储实例带 `is_standby` / `instance_role` /
/// `instance_inner_role` / `receivers` / `ejectors` / `shard_id`；
/// 代理实例带 `storageinstance_list` / `spider_role`。
#[derive(Deserialize, Serialize, Debug, Clone)]
pub struct InstanceInfo {
    pub ip: String,
    pub port: u64,
    pub immute_domain: String,
    #[serde(default)]
    pub phase: String,
    #[serde(default)]
    pub status: String,
    pub access_layer: String,
    pub machine_type: String,

    // 存储实例独有
    #[serde(default)]
    pub is_standby: bool,
    #[serde(default)]
    pub instance_role: String,
    #[serde(default)]
    pub instance_inner_role: String,
    #[serde(default)]
    pub receivers: Vec<Endpoint>,
    #[serde(default)]
    pub ejectors: Vec<Endpoint>,
    #[serde(default)]
    pub shard_id: i64,

    // 代理实例独有
    #[serde(default)]
    pub storageinstance_list: Vec<Endpoint>,
    #[serde(default)]
    pub spider_role: String,

    // 公共字段
    pub bk_instance_id: i64,
    pub bk_biz_id: i64,
    pub bk_cloud_id: i64,
    pub cluster_type: String,
    pub cluster_id: i64,
    pub db_module_id: i64,
}

#[derive(Deserialize, Serialize, Debug, Clone)]
pub struct Endpoint {
    pub ip: String,
    pub port: u64,
}

pub async fn list_instance_info(
    bk_cloud_id: u64,
    nginx_addrs: &[String],
    ports: &[u64],
) -> Result<Vec<InstanceInfo>> {
    let v: Vec<InstanceInfo> =
        get(bk_cloud_id, nginx_addrs, "mysql/list_instance_info", ports).await?;
    if v.is_empty() {
        anyhow::bail!("no instance info");
    }
    Ok(v)
}
