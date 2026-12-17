use super::Preset;
use super::builder::{apply_preset, normalize_ticket_id};
use crate::config::model::{
    Address, ChecksumConfig as ModelConfig, Cluster, FilterConfig, InnerRole, TargetAddress,
};
use crate::reverse_api::{self, ChecksumConfig, Endpoint, InstanceInfo};
use anyhow::{Context, Result};
use std::path::PathBuf;

pub async fn generate_gen_config(
    bk_cloud_id: u64,
    nginx_addrs: &[String],
    ports: &[u64],
    preset: Preset,
    ticket_id: Option<&str>,
) -> Result<()> {
    let configs = reverse_api::checksum_config(bk_cloud_id, nginx_addrs, ports).await?;
    let infos = reverse_api::list_instance_info(bk_cloud_id, nginx_addrs, ports).await?;

    let mut generated = Vec::with_capacity(configs.len());
    for remote in &configs {
        match build_config(remote, &infos, preset, ticket_id)? {
            Some(cfg) => generated.push((remote.port, cfg)),
            None => println!(
                "skip {}:{} (role={}): no receivers",
                remote.ip, remote.port, remote.role
            ),
        }
    }
    generated.sort_by_key(|(port, _)| *port);

    let ticket_id = normalize_ticket_id(preset, ticket_id)?;
    for (port, cfg) in generated {
        let path = PathBuf::from(config_file_name(port, preset, ticket_id.as_deref()));
        let yaml = serde_yml::to_string(&cfg)?;
        std::fs::write(&path, yaml).with_context(|| format!("write {}", path.display()))?;
        println!("generated config {}", path.display());
    }
    Ok(())
}

fn config_file_name(port: u64, preset: Preset, ticket_id: Option<&str>) -> String {
    match preset {
        Preset::Daily => format!("checksum_{port}.yaml"),
        Preset::Once => format!("checksum_{port}_once.yaml"),
        Preset::Ticket => format!(
            "checksum_{port}_{}.yaml",
            ticket_id.expect("ticket id validated")
        ),
    }
}

fn build_config(
    remote: &ChecksumConfig,
    infos: &[InstanceInfo],
    preset: Preset,
    ticket_id: Option<&str>,
) -> Result<Option<ModelConfig>> {
    let inner_role = parse_inner_role(&remote.role)?;

    let mut cfg = ModelConfig::default();
    apply_preset(&mut cfg, preset, ticket_id)?;

    cfg.bk_biz_id = remote.bk_biz_id;
    cfg.cluster = Cluster {
        id: remote.cluster_id,
        immute_domain: remote.immute_domain.clone(),
    };
    cfg.inner_role = inner_role;
    cfg.schedule = remote.schedule.clone();
    cfg.api_url = remote.api_url.clone();
    cfg.username = remote.user.clone();
    cfg.password = remote.password.clone();
    cfg.enable = remote.enable;
    if !remote.runtime.is_empty() {
        cfg.timeout = humantime::parse_duration(&remote.runtime)
            .with_context(|| format!("bad run-time: {}", remote.runtime))?;
    }
    cfg.filter_config = convert_filter(&remote.filter);

    // slave 没有同步节点，不填 target；仍然生成配置，启动时按 inner_role 直接退出
    if inner_role == InnerRole::Slave {
        let (host, port) = infos
            .iter()
            .find(|i| i.ip == remote.ip && i.port == remote.port)
            .or_else(|| infos.iter().find(|i| i.port == remote.port))
            .map(|i| (i.ip.clone(), i.port))
            .unwrap_or_else(|| (remote.ip.clone(), remote.port));
        cfg.source = Address { host, port };
        return Ok(Some(cfg));
    }

    if !apply_topology(&mut cfg, remote, infos)? {
        return Ok(None);
    }
    Ok(Some(cfg))
}

fn parse_inner_role(role: &str) -> Result<InnerRole> {
    match role {
        "master" | "primary" => Ok(InnerRole::Master),
        "slave" | "standby" => Ok(InnerRole::Slave),
        "repeater" => Ok(InnerRole::Repeater),
        other => anyhow::bail!("unknown inner role: {other}"),
    }
}

fn convert_filter(f: &reverse_api::ChecksumFilterConfig) -> FilterConfig {
    let (databases, databases_regex) = split_patterns(
        f.databases
            .iter()
            .chain(f.databases_regex.iter())
            .map(String::as_str),
    );
    let (tables, tables_regex) = split_patterns(
        f.tables
            .iter()
            .chain(f.tables_regex.iter())
            .map(String::as_str),
    );
    let (ignore_databases, ignore_databases_regex) = split_patterns(
        f.ignore_databases
            .iter()
            .chain(f.ignore_databases_regex.iter())
            .map(String::as_str)
            .chain(std::iter::once("bak_%")),
    );
    let (ignore_tables, ignore_tables_regex) = split_patterns(
        f.ignore_tables
            .iter()
            .chain(f.ignore_tables_regex.iter())
            .map(String::as_str),
    );
    FilterConfig {
        databases,
        tables,
        ignore_databases,
        ignore_tables,
        databases_regex,
        tables_regex,
        ignore_databases_regex,
        ignore_tables_regex,
    }
}

/// 对齐 Go SetFilter：不含通配符的进普通列表，含 `*`/`?`/`%` 的转正则以 `|` 拼接。
fn split_patterns<'a>(
    patterns: impl IntoIterator<Item = &'a str>,
) -> (Vec<String>, Option<String>) {
    let mut plain = Vec::new();
    let mut regex = Vec::new();
    for p in patterns {
        if p.contains(['*', '?', '%']) {
            regex.push(glob_to_regex(p));
        } else {
            plain.push(p.to_string());
        }
    }
    let regex = if regex.is_empty() {
        None
    } else {
        Some(regex.join("|"))
    };
    (plain, regex)
}

fn glob_to_regex(p: &str) -> String {
    let mut out = String::with_capacity(p.len());
    for ch in p.chars() {
        match ch {
            '.' => out.push_str("\\."),
            '*' | '%' => out.push_str(".*"),
            '?' => out.push('.'),
            c => out.push(c),
        }
    }
    out
}

/// 填充 source / target；没有下游同步节点时返回 false。
fn apply_topology(
    cfg: &mut ModelConfig,
    remote: &ChecksumConfig,
    infos: &[InstanceInfo],
) -> Result<bool> {
    let local = infos
        .iter()
        .find(|i| i.ip == remote.ip && i.port == remote.port)
        .or_else(|| infos.iter().find(|i| i.port == remote.port))
        .with_context(|| format!("list_instance_info 中找不到 {}:{}", remote.ip, remote.port))?;
    let local_ep = Endpoint {
        ip: local.ip.clone(),
        port: local.port,
    };

    cfg.source = Address {
        host: local.ip.clone(),
        port: local.port,
    };
    let targets: Vec<&Endpoint> = local
        .receivers
        .iter()
        .filter(|e| !same_endpoint(e, &local_ep))
        .collect();
    if targets.is_empty() {
        return Ok(false);
    }
    let lead_idx = targets
        .iter()
        .position(|e| is_standby(infos, e))
        .unwrap_or(0);
    cfg.lead_target = target_addr(targets[lead_idx]);
    cfg.other_targets = targets
        .iter()
        .enumerate()
        .filter(|(i, _)| *i != lead_idx)
        .map(|(_, e)| target_addr(e))
        .collect();
    Ok(true)
}

fn same_endpoint(a: &Endpoint, b: &Endpoint) -> bool {
    a.ip == b.ip && a.port == b.port
}

fn is_standby(infos: &[InstanceInfo], ep: &Endpoint) -> bool {
    infos
        .iter()
        .find(|i| i.ip == ep.ip && i.port == ep.port)
        .is_some_and(|i| i.is_standby)
}

fn target_addr(ep: &Endpoint) -> TargetAddress {
    TargetAddress {
        addr: Address {
            host: ep.ip.clone(),
            port: ep.port,
        },
        dts_master_addr: None,
    }
}
