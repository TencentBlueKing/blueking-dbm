use crate::config;
use crate::snapshot::dts_api::core::{HTTP, PATH_SOURCES, Resp, api_url};
use anyhow::Context;
use tracing::{info, instrument};

#[derive(serde::Deserialize)]
pub struct DtsSourceEntry {
    host: String,
    port: u64,
    source_name: String,
}

/// 查询 DTS 的 source 列表，返回 `host`/`port` 与 `source_addr` 匹配的 `source_name`。
///
/// 同一个源地址可能对应多条记录（一个源配了多条同步链路），所以这里返回的是
/// 候选集合；由上层再结合 target 收敛到唯一的 task，不做「只取第一条」的假设。
#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        source_host = %source_addr.host,
        source_port = source_addr.port,
    ),
    err
)]
pub async fn find_sources(
    dts_master_addr: &config::model::Address,
    source_addr: &config::model::Address,
) -> anyhow::Result<Vec<String>> {
    let url = api_url(dts_master_addr, PATH_SOURCES);

    let resp = HTTP
        .get(&url)
        .send()
        .await
        .with_context(|| format!("send dts request failed: GET {url}"))?
        .error_for_status()
        .with_context(|| format!("dts returned an error status: GET {url}"))?;

    let dts_source_entries = resp
        .json::<Resp<Vec<DtsSourceEntry>>>()
        .await
        .with_context(|| format!("decode dts response failed: GET {url}"))?
        .data;

    let total = dts_source_entries.len();
    let source_names: Vec<String> = dts_source_entries
        .into_iter()
        .filter(|x| x.host == source_addr.host && x.port == source_addr.port)
        .map(|x| x.source_name)
        .collect();

    if source_names.is_empty() {
        info!(
            "dts {}:{} has no source matching {}:{}, {total} source record(s) in total",
            dts_master_addr.host, dts_master_addr.port, source_addr.host, source_addr.port
        );
    } else {
        info!(
            "dts {}:{} matched source {}:{} -> {:?}",
            dts_master_addr.host,
            dts_master_addr.port,
            source_addr.host,
            source_addr.port,
            source_names
        );
    }

    Ok(source_names)
}
