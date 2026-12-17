use crate::cli::{Cli, Preset};
use crate::config;
use anyhow::Result;
use schemars::schema_for;
use serde_json::Value;
use std::collections::HashMap;
use std::fs::read_to_string;
use std::path::PathBuf;
use std::time::Duration;

pub fn build_config(cli: &Cli) -> Result<()> {
    let config_path = cli
        .config_path
        .as_ref()
        .ok_or_else(|| anyhow::anyhow!("-c/--config-path is required"))?;
    let pb = PathBuf::from(config_path);
    let pb = pb.canonicalize()?;
    let content = read_to_string(&pb)?;
    let file_config: config::model::ChecksumConfig = serde_yml::from_str(&content)?;
    let file_filter = file_config.filter_config.clone();
    let mut checksum_config = file_config;

    let mut merged_filter = config::model::FilterConfig::default();
    merged_filter.merge_config(&file_filter);
    checksum_config.filter_config = merged_filter;

    if let Some(username) = &cli.username {
        checksum_config.username = username.clone()
    }
    if let Some(password) = &cli.password {
        checksum_config.password = password.clone()
    }
    if let Some(resume) = cli.resume {
        checksum_config.resume = resume
    }

    config::validate(&checksum_config)?;

    checksum_config
        .filter_config
        .inject_workspace_tables(&checksum_config.workspace.clone());

    config::init_static_config(checksum_config)?;
    Ok(())
}

pub fn generate_default_config(preset: Preset, ticket_id: Option<&str>) -> Result<()> {
    let mut cfg = config::model::ChecksumConfig::default();
    let preset_comment = preset_comment(preset, ticket_id)?;
    apply_preset(&mut cfg, preset, ticket_id)?;

    let yaml = serde_yml::to_string(&cfg).expect("serialize default config");

    let schema_value = schema_for!(config::model::ChecksumConfig).to_value();

    // struct 自身的 description → 头部注释块
    let struct_desc = schema_value
        .as_object()
        .and_then(|o| o.get("description"))
        .and_then(|d| d.as_str())
        .unwrap_or("");

    // 所有字段的 description → 逐行注释
    let descriptions = extract_descriptions(&schema_value);

    let commented = inject_comments(&yaml, &descriptions);

    let header_block: String = struct_desc
        .lines()
        .map(|line| format!("# {line}\n"))
        .collect();

    print!(
        "# ============================================================\n\
        # mysql-table-checksum-rs 配置文件\n\
        # ============================================================\n\
        {preset_comment}\
        {header_block}\
        \n\
        {commented}"
    );
    Ok(())
}

/// 按预设设置 resume / auto_renew / timeout / 结果表 / 进度表 / 日志目录。
pub(super) fn apply_preset(
    cfg: &mut config::model::ChecksumConfig,
    preset: Preset,
    ticket_id: Option<&str>,
) -> Result<()> {
    let id = normalize_ticket_id(preset, ticket_id)?;
    let (result_tbl, chunk_iter_tbl, log_path) = match (preset, id) {
        (Preset::Once, _) => (
            "checksum_once".to_string(),
            "chunk_iter_once".to_string(),
            "logs/checksum_once".to_string(),
        ),
        (Preset::Ticket, Some(id)) => (
            format!("checksum_{id}"),
            format!("chunk_iter_{id}"),
            format!("logs/checksum_{id}"),
        ),
        (Preset::Ticket, None) => unreachable!(),
        (Preset::Daily, _) => (
            "checksum".to_string(),
            "chunk_iter".to_string(),
            "logs/checksum".to_string(),
        ),
    };

    cfg.resume = preset != Preset::Once;
    cfg.auto_renew = preset == Preset::Daily;
    cfg.timeout = match preset {
        Preset::Once | Preset::Ticket => Duration::from_hours(48),
        Preset::Daily => Duration::from_hours(2),
    };
    cfg.workspace.result_tbl = result_tbl;
    cfg.workspace.chunk_iter_tbl = chunk_iter_tbl;
    cfg.log_config.path = log_path;
    Ok(())
}

fn preset_comment(preset: Preset, ticket_id: Option<&str>) -> Result<String> {
    let id = normalize_ticket_id(preset, ticket_id)?;
    Ok(match preset {
        Preset::Once => "# 预设: once — 一次性校验：resume=false, auto_renew=false\n\
             # 结果表 checksum_once，跑完退出，结果保留在结果表；不可续跑\n"
            .to_string(),
        Preset::Ticket => {
            let id = id.expect("ticket id validated");
            format!(
                "# 预设: ticket（ticket_id={id}）— 单据轮次：resume=true, auto_renew=false\n\
                 # 结果表 checksum_{id}，可续跑，跑完再次启动提示 nothing to do\n"
            )
        }
        Preset::Daily => "# 预设: daily — 日常轮转：resume=true, auto_renew=true\n\
             # 结果表 checksum，每轮结束归档到 checksum_history 并清空，自动开始下一轮\n"
            .to_string(),
    })
}

pub(super) fn normalize_ticket_id(
    preset: Preset,
    ticket_id: Option<&str>,
) -> Result<Option<String>> {
    if preset != Preset::Ticket {
        return Ok(None);
    }
    let id = ticket_id.unwrap_or_default().trim();
    if id.is_empty() {
        anyhow::bail!("ticket 预设必须指定 --ticket-id");
    }
    if !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
        anyhow::bail!("ticket_id 只允许字母、数字和下划线: `{id}`");
    }
    Ok(Some(id.to_string()))
}

/// 输出建号 / 授权 SQL（纯 GRANT 与 CREATE USER + GRANT 两个版本）。
///
/// 账号密码用 `<user>` / `<password>` 占位，执行前由使用者替换。
pub fn print_grant_sql(workspace_db: &str) -> Result<()> {
    if workspace_db.contains('`') {
        anyhow::bail!("workspace_db 不能包含反引号: `{workspace_db}`");
    }
    print!(
        "# 执行前把 <user> / <password> 替换成实际值；主从每个实例都要执行\n\
         # 权限：SELECT 读业务表 / PROCESS 取 Threads_running / RELOAD FTWRL 对齐快照\n\
         #       REPLICATION CLIENT 取位点 / SUPER 停止与启动复制（5.x 必需，8.0 可用）\n\
         \n\
         # ---- 版本一：纯 GRANT（账号已存在）----\n\
         GRANT SELECT, PROCESS, RELOAD, REPLICATION CLIENT, SUPER ON *.* TO '<user>'@'%';\n\
         GRANT ALL ON `{workspace_db}`.* TO '<user>'@'%';\n\
         \n\
         # ---- 版本二：CREATE USER + GRANT（账号不存在）----\n\
         CREATE USER IF NOT EXISTS '<user>'@'%' IDENTIFIED WITH mysql_native_password BY '<password>';\n\
         GRANT SELECT, PROCESS, RELOAD, REPLICATION CLIENT, SUPER ON *.* TO '<user>'@'%';\n\
         GRANT ALL ON `{workspace_db}`.* TO '<user>'@'%';\n\
         \n\
         # 版本差异：\n\
         # - MySQL 5.5：无 CREATE USER，用 GRANT 带 IDENTIFIED BY：\n\
         #   GRANT SELECT, PROCESS, RELOAD, SUPER, REPLICATION CLIENT ON *.* TO '<user>'@'%' IDENTIFIED BY '<password>';\n\
         # - MySQL 5.6：无 IF NOT EXISTS / IDENTIFIED WITH，改为：\n\
         #   CREATE USER '<user>'@'%' IDENTIFIED BY '<password>';\n\
         # - MySQL 8.0：不想给 SUPER 时，把 SUPER 换成 REPLICATION_SLAVE_ADMIN\n"
    );
    Ok(())
}

/// 只提取顶层 properties 的 description，不递归子 struct
fn extract_descriptions(schema: &Value) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let props = schema
        .as_object()
        .and_then(|o| o.get("properties"))
        .and_then(|p| p.as_object());
    if let Some(props) = props {
        for (name, prop_schema) in props {
            if let Some(desc) = prop_schema
                .as_object()
                .and_then(|o| o.get("description"))
                .and_then(|d| d.as_str())
            {
                map.insert(name.clone(), desc.to_string());
            }
        }
    }
    map
}

/// 有 description 的字段 → 逐行注释；没有的 → 不加注释
fn inject_comments(yaml: &str, descriptions: &HashMap<String, String>) -> String {
    let mut result = String::new();
    for line in yaml.lines() {
        let trimmed = line.trim_start();
        if let Some(key) = trimmed.split(':').next() {
            let key = key.trim();
            if let Some(comment) = descriptions.get(key) {
                let indent = &line[..line.len() - trimmed.len()];
                for cline in comment.lines() {
                    result.push_str(&format!("{indent}# {cline}\n"));
                }
            }
        }
        result.push_str(line);
        result.push('\n');
    }
    result
}
