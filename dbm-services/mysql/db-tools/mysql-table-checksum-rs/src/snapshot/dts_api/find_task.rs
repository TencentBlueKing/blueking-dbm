use crate::config;
use crate::db;
use crate::snapshot::dts_api::core::{HTTP, PATH_TASKS, Resp, api_url};
use anyhow::Context;
use tracing::{info, instrument};

#[derive(serde::Deserialize)]
pub struct TaskEntry {
    name: String,
    source_config: SourceConfig,
    target_config: TargetConfig,
}
#[derive(serde::Deserialize)]
struct SourceConfig {
    source_conf: Vec<SourceConfEntry>,
}

#[derive(serde::Deserialize)]
struct SourceConfEntry {
    source_name: String,
}

#[derive(serde::Deserialize)]
struct TargetConfig {
    host: String,
    port: u64,
}

/// 在 DTS 上找出 `target_addr` 对应的唯一同步任务。
///
/// 匹配条件：`target_config.host/port` 与 target 一致，且 `source_conf` 里存在
/// 命中 `dts_source_names` 的来源。命中多条时直接报错 —— 停错任务不可逆，
/// 宁可不跑也不能猜。
#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        target_host = %target_addr.host,
        target_port = target_addr.port,
        source_candidates = ?dts_source_names,
    ),
    err
)]
pub async fn find_task(
    dts_master_addr: &config::model::Address,
    dts_source_names: &[String],
    target_addr: &config::model::Address,
) -> anyhow::Result<db::DtsTaskMeta> {
    let url = api_url(dts_master_addr, PATH_TASKS);

    let resp = HTTP
        .get(&url)
        .send()
        .await
        .with_context(|| format!("send dts request failed: GET {url}"))?
        .error_for_status()
        .with_context(|| format!("dts returned an error status: GET {url}"))?;

    let task_entries = resp
        .json::<Resp<Vec<TaskEntry>>>()
        .await
        .with_context(|| format!("decode dts response failed: GET {url}"))?
        .data;

    let mut matched = task_entries
        .into_iter()
        .filter_map(|t| {
            if t.target_config.host != target_addr.host || t.target_config.port != target_addr.port
            {
                return None;
            }
            let source_name = t
                .source_config
                .source_conf
                .iter()
                .find(|s| dts_source_names.contains(&s.source_name))?
                .source_name
                .clone();
            Some(db::DtsTaskMeta {
                task_name: t.name,
                source_name,
            })
        })
        .collect::<Vec<db::DtsTaskMeta>>();

    match matched.len() {
        1 => {}
        0 => anyhow::bail!(
            "no dts task on {}:{} syncs source candidates {:?} to target {}:{}",
            dts_master_addr.host,
            dts_master_addr.port,
            dts_source_names,
            target_addr.host,
            target_addr.port
        ),
        n => anyhow::bail!(
            "{n} dts tasks on {}:{} match target {}:{} with source candidates {:?}, \
             expected exactly 1: {:?}",
            dts_master_addr.host,
            dts_master_addr.port,
            target_addr.host,
            target_addr.port,
            dts_source_names,
            matched.iter().map(|m| &m.task_name).collect::<Vec<_>>()
        ),
    }

    let meta = matched.pop().expect("checked len == 1");
    info!(
        "target {}:{} syncs via dts {}:{} as task {} (source {})",
        target_addr.host,
        target_addr.port,
        dts_master_addr.host,
        dts_master_addr.port,
        meta.task_name,
        meta.source_name
    );
    Ok(meta)
}
