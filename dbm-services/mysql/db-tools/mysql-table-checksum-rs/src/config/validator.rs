use crate::config::model::{ChecksumConfig, InnerRole, TargetAddress};
use anyhow::Result;

pub fn validate(cfg: &ChecksumConfig) -> Result<()> {
    if cfg.re_split.as_millis() < 500 {
        return Err(anyhow::anyhow!(
            "too small re_split, must bigger than 500ms"
        ));
    }

    if !(cfg.re_split_factor.is_finite() && cfg.re_split_factor > 1.0) {
        return Err(anyhow::anyhow!(
            "invalid re_split_factor: {}, must be finite and > 1.0",
            cfg.re_split_factor
        ));
    }

    // auto_renew 的归档重开逻辑只在 resume 分支里执行（见 ensure_chunk_iters），
    // resume=false 时配了也不生效，属于静默失效：直接拒绝，别让人以为它在工作。
    if cfg.auto_renew && !cfg.resume {
        return Err(anyhow::anyhow!(
            "auto_renew requires resume=true (归档重开只在续跑流程里生效)"
        ));
    }

    validate_targets(cfg)?;
    validate_no_backtick(cfg)?;
    validate_dts_master_addr(cfg)?;

    if cfg.table_map_config.as_ref().is_some_and(|t| !t.is_empty()) {
        validate_table_map_mode(cfg)?;
    }

    Ok(())
}

/// master / repeater 必须至少有一个 target（lead_target），否则无从校验。
fn validate_targets(cfg: &ChecksumConfig) -> Result<()> {
    if !matches!(cfg.inner_role, InnerRole::Master | InnerRole::Repeater) {
        return Ok(());
    }
    let lead = &cfg.lead_target.addr;
    if lead.host.trim().is_empty() {
        return Err(anyhow::anyhow!(
            "inner_role={} requires lead_target, but lead_target.host is empty",
            cfg.inner_role
        ));
    }
    if !(1..=65535).contains(&lead.port) {
        return Err(anyhow::anyhow!(
            "inner_role={} requires lead_target, lead_target.port must be in 1..=65535, got {}",
            cfg.inner_role,
            lead.port
        ));
    }
    Ok(())
}

/// 校验各 target 上可选的 DTS 管控地址。
///
/// `dts_master_addr` 只在 `synced=true` 时被使用（`resolve_dts_meta` 会跳过非 synced 的流程），
/// 配在 `synced=false` 下属于静默失效，和 `auto_renew` 那条一样直接拒绝，
/// 避免让人以为对齐走的是 DTS。
fn validate_dts_master_addr(cfg: &ChecksumConfig) -> Result<()> {
    let mut targets: Vec<(String, &TargetAddress)> =
        vec![("lead_target".to_string(), &cfg.lead_target)];
    for (i, t) in cfg.other_targets.iter().enumerate() {
        targets.push((format!("other_targets[{i}]"), t));
    }

    for (field, target) in targets {
        let Some(dts) = &target.dts_master_addr else {
            continue;
        };

        if !cfg.synced {
            return Err(anyhow::anyhow!(
                "{field}.dts_master_addr is set but synced=false, \
                 DTS 对齐只在 synced=true 时生效"
            ));
        }

        if dts.host.trim().is_empty() {
            return Err(anyhow::anyhow!("{field}.dts_master_addr.host is empty"));
        }

        if !(1..=65535).contains(&dts.port) {
            return Err(anyhow::anyhow!(
                "{field}.dts_master_addr.port must be in 1..=65535, got {}",
                dts.port
            ));
        }

        // 同一个 host:port 不可能既是 MySQL 又是 DTS 管控口，几乎必然是抄错了一行
        if dts.host == target.addr.host && dts.port == target.addr.port {
            return Err(anyhow::anyhow!(
                "{field}.dts_master_addr duplicates the target address {}:{}, \
                 请确认 dts 管控口是否填错了",
                dts.host,
                dts.port
            ));
        }
    }

    Ok(())
}

fn validate_no_backtick(cfg: &ChecksumConfig) -> Result<()> {
    let fc = &cfg.filter_config;
    for name in fc
        .databases
        .iter()
        .chain(fc.ignore_databases.iter())
        .chain(fc.tables.iter())
        .chain(fc.ignore_tables.iter())
    {
        if name.contains('`') {
            return Err(anyhow::anyhow!(
                "backtick in filter name is not allowed: `{name}`"
            ));
        }
    }

    let ws = &cfg.workspace;
    for (field, value) in [
        ("workspace.db", ws.db.as_str()),
        ("workspace.result_tbl", ws.result_tbl.as_str()),
        ("workspace.chunk_plan_tbl", ws.chunk_iter_tbl.as_str()),
    ] {
        if value.contains('`') {
            return Err(anyhow::anyhow!(
                "backtick in {field} is not allowed: `{value}`"
            ));
        }
    }

    if let Some(entries) = &cfg.table_map_config {
        for e in entries {
            if e.source.contains('`') || e.target.contains('`') {
                return Err(anyhow::anyhow!(
                    "backtick in table_map entry is not allowed: {} -> {}",
                    e.source,
                    e.target
                ));
            }
        }
    }

    Ok(())
}

fn validate_table_map_mode(cfg: &ChecksumConfig) -> Result<()> {
    if !cfg.other_targets.is_empty() {
        return Err(anyhow::anyhow!(
            "table_map_config is set but other_targets is not empty, only 1 target allowed in table-map mode"
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::model::Address;

    fn addr(host: &str, port: u64) -> Address {
        Address {
            host: host.to_string(),
            port,
        }
    }

    fn cfg_with_dts(addr: Address, dts: Option<Address>) -> ChecksumConfig {
        ChecksumConfig {
            lead_target: TargetAddress {
                addr,
                dts_master_addr: dts,
            },
            ..Default::default()
        }
    }

    fn cfg_with_target() -> ChecksumConfig {
        ChecksumConfig {
            lead_target: TargetAddress {
                addr: addr("192.168.0.2", 20000),
                dts_master_addr: None,
            },
            ..Default::default()
        }
    }

    #[test]
    fn auto_renew_without_resume_is_rejected() {
        let cfg = ChecksumConfig {
            auto_renew: true,
            resume: false,
            ..Default::default()
        };
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(
            err.contains("auto_renew"),
            "应指出是 auto_renew 的问题: {err}"
        );
    }

    #[test]
    fn auto_renew_with_resume_passes() {
        let cfg = ChecksumConfig {
            auto_renew: true,
            resume: true,
            ..cfg_with_target()
        };
        validate(&cfg).unwrap();
    }

    #[test]
    fn resume_without_auto_renew_passes() {
        let cfg = ChecksumConfig {
            auto_renew: false,
            resume: true,
            ..cfg_with_target()
        };
        validate(&cfg).unwrap();
    }

    // ── targets ─────────────────────────────────────────────────

    #[test]
    fn master_without_target_is_rejected() {
        let cfg = ChecksumConfig {
            inner_role: InnerRole::Master,
            ..Default::default()
        };
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(
            err.contains("requires lead_target"),
            "应指出缺少 target: {err}"
        );
    }

    #[test]
    fn repeater_without_target_is_rejected() {
        let cfg = ChecksumConfig {
            inner_role: InnerRole::Repeater,
            ..Default::default()
        };
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(
            err.contains("requires lead_target"),
            "应指出缺少 target: {err}"
        );
    }

    #[test]
    fn slave_without_target_passes() {
        let cfg = ChecksumConfig {
            inner_role: InnerRole::Slave,
            ..Default::default()
        };
        validate(&cfg).unwrap();
    }

    #[test]
    fn master_with_target_passes() {
        validate(&cfg_with_target()).unwrap();
    }

    // ── dts_master_addr ──────────────────────────────────────────

    #[test]
    fn dts_addr_without_synced_is_rejected() {
        let mut cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.9.9", 18301)));
        cfg.synced = false;
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(err.contains("synced=false"), "应指出 synced 未开启: {err}");
    }

    #[test]
    fn dts_addr_with_synced_passes() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.9.9", 18301)));
        validate(&cfg).unwrap();
    }

    #[test]
    fn dts_addr_empty_host_is_rejected() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("  ", 18301)));
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(err.contains("host is empty"), "应指出 host 为空: {err}");
    }

    #[test]
    fn dts_addr_bad_port_is_rejected() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.9.9", 0)));
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(err.contains("1..=65535"), "应指出端口越界: {err}");
    }

    #[test]
    fn dts_addr_duplicating_target_is_rejected() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.0.2", 20000)));
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(
            err.contains("duplicates"),
            "应指出与 target 地址重复: {err}"
        );
    }

    #[test]
    fn dts_addr_same_host_other_port_passes() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.0.2", 18301)));
        validate(&cfg).unwrap();
    }

    #[test]
    fn dts_addr_port_upper_bound_passes() {
        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.9.9", 65535)));
        validate(&cfg).unwrap();

        let cfg = cfg_with_dts(addr("192.168.0.2", 20000), Some(addr("192.168.9.9", 65536)));
        let err = validate(&cfg).unwrap_err().to_string();
        assert!(err.contains("1..=65535"), "应指出端口越界: {err}");
    }

    #[test]
    fn dts_addr_on_other_target_reports_its_index() {
        // 多 target 场景下错误必须定位到具体哪一个，否则只能挨个翻配置
        let cfg = ChecksumConfig {
            lead_target: TargetAddress {
                addr: addr("192.168.0.2", 20000),
                dts_master_addr: None,
            },
            other_targets: vec![
                TargetAddress {
                    addr: addr("192.168.0.3", 20000),
                    dts_master_addr: Some(addr("192.168.9.9", 18301)),
                },
                TargetAddress {
                    addr: addr("192.168.0.4", 20000),
                    dts_master_addr: Some(addr("192.168.9.9", 0)),
                },
            ],
            ..Default::default()
        };

        let err = validate(&cfg).unwrap_err().to_string();
        assert!(
            err.contains("other_targets[1]"),
            "应定位到出错的 target: {err}"
        );
        assert!(
            !err.contains("other_targets[0]"),
            "不该误报第一个 target: {err}"
        );
    }

    #[test]
    fn dts_addr_on_all_targets_valid_passes() {
        let cfg = ChecksumConfig {
            lead_target: TargetAddress {
                addr: addr("192.168.0.2", 20000),
                dts_master_addr: Some(addr("192.168.9.9", 18301)),
            },
            other_targets: vec![TargetAddress {
                addr: addr("192.168.0.3", 20000),
                dts_master_addr: Some(addr("192.168.9.8", 18301)),
            }],
            ..Default::default()
        };

        validate(&cfg).unwrap();
    }
}
