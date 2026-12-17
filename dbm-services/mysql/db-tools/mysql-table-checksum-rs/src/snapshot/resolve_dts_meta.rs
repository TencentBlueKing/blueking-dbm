use crate::snapshot::dts_api;
use crate::{config, db};
use tracing::{info, instrument};

/// 为每个经过 DTS 的 target 解析出唯一的同步任务，写入 `dts_task`。
///
/// 非 DTS target（`dts_master_addr` 为 None）直接跳过，不产生任何请求。
/// 所有 target 的错误收集后一起报告：只报第一个会让多 target 场景来回试。
#[instrument(
    skip_all,
    fields(source_host = %source_wp.host, source_port = source_wp.port),
    err
)]
pub async fn resolve_dts_meta(
    source_wp: &db::WrapPool,
    lead_target_wp: &mut db::WrapPool,
    other_target_wps: &mut [db::WrapPool],
) -> anyhow::Result<()> {
    let mut errors: Vec<String> = Vec::new();

    for tp in std::iter::once(lead_target_wp).chain(other_target_wps.iter_mut()) {
        if let Err(e) = resolve(source_wp, tp).await {
            // {e:#} 保留 anyhow 的 context 链（哪个 URL、哪一步失败），
            // 直接用 to_string() 只剩最外层一句话
            errors.push(format!("{e:#}"));
        }
    }

    if errors.is_empty() {
        Ok(())
    } else {
        anyhow::bail!(
            "resolve dts task failed for {} target(s):\n  {}",
            errors.len(),
            errors.join("\n  ")
        )
    }
}

#[instrument(
    skip_all,
    fields(target_host = %target_wp.host, target_port = target_wp.port),
    err
)]
async fn resolve(source_wp: &db::WrapPool, target_wp: &mut db::WrapPool) -> anyhow::Result<()> {
    let Some(dts_master_addr) = target_wp.dts_master_addr.clone() else {
        return Ok(());
    };

    let source_addr = config::model::Address {
        host: source_wp.host.clone(),
        port: source_wp.port,
    };
    let dts_source_names = dts_api::find_sources(&dts_master_addr, &source_addr).await?;
    if dts_source_names.is_empty() {
        anyhow::bail!(
            "no dts source on {}:{} matches source {}:{}, \
             cannot locate the sync task for target {}:{}",
            dts_master_addr.host,
            dts_master_addr.port,
            source_wp.host,
            source_wp.port,
            target_wp.host,
            target_wp.port
        );
    }

    let target_addr = config::model::Address {
        host: target_wp.host.clone(),
        port: target_wp.port,
    };
    let dts_task_meta =
        dts_api::find_task(&dts_master_addr, &dts_source_names, &target_addr).await?;

    info!(
        "target {}:{} syncs via dts {}:{} as task {} (source {})",
        target_wp.host,
        target_wp.port,
        dts_master_addr.host,
        dts_master_addr.port,
        dts_task_meta.task_name,
        dts_task_meta.source_name
    );

    target_wp.dts_task = Some(dts_task_meta);
    Ok(())
}
