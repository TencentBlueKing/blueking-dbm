use crate::config::model::ChecksumConfig;
use anyhow::{Context, Result, bail};
use reqwest::Client;
use serde::Deserialize;
use serde_json::json;
use std::path::PathBuf;
use tracing::info;

pub async fn reschedule(config_path: &str, staff: &str) -> Result<()> {
    let config_path = if std::path::Path::new(config_path).is_absolute() {
        PathBuf::from(config_path)
    } else {
        std::env::current_dir()?.join(config_path)
    };
    let content = std::fs::read_to_string(&config_path)
        .with_context(|| format!("read {}", config_path.display()))?;
    let cfg: ChecksumConfig = serde_yml::from_str(&content)?;

    let api_url = cfg.api_url.trim_end_matches('/').to_string();
    if api_url.is_empty() {
        bail!("api_url is empty in {}", config_path.display());
    }
    let client = Client::new();

    // 1. 列出已有条目，删除同一端口（mysql-checksum-{port}*）的旧任务
    let entries_url = format!("{api_url}/entries");
    let entries_body = http_ok(client.get(&entries_url)).await?;
    let entries: EntriesResp =
        serde_json::from_str(&entries_body).with_context(|| format!("parse {entries_url}"))?;

    let prefix = format!("mysql-checksum-{}", cfg.source.port);
    for entry in &entries.entries {
        if !entry.job.name.starts_with(&prefix) {
            continue;
        }
        let url = format!("{api_url}/delete");
        let body = json!({
            "name": entry.job.name,
            "permanent": true,
        });
        let resp = http_ok(client.post(&url).json(&body)).await?;
        let deleted: EntryId =
            serde_json::from_str(&resp).with_context(|| format!("parse {url}"))?;
        info!(
            "reschedule delete entry name={} ID={}",
            entry.job.name, deleted.entry_id
        );
        println!(
            "reschedule delete entry name={} ID={}",
            entry.job.name, deleted.entry_id
        );
    }

    // 2. 注册新条目
    let exe = std::env::current_exe()?;
    let job_name = format!("mysql-checksum-{}", cfg.source.port);
    let url = format!("{api_url}/create_or_replace");
    let body = json!({
        "job": {
            "name": job_name,
            "command": exe.to_string_lossy(),
            "args": ["-c", config_path.to_string_lossy()],
            "schedule": cfg.schedule,
            "creator": staff,
            "enable": true,
            "work_dir": "",
            "overlap": false,
        },
        "permanent": true,
    });
    let resp = http_ok(client.post(&url).json(&body)).await?;
    let created: EntryId = serde_json::from_str(&resp).with_context(|| format!("parse {url}"))?;
    println!(
        "reschedule add entry name={job_name} entry_id={}",
        created.entry_id
    );
    Ok(())
}

async fn http_ok(req: reqwest::RequestBuilder) -> Result<String> {
    let resp = req.send().await?;
    let status = resp.status();
    let body = resp.text().await?;
    if !status.is_success() {
        bail!("http {status}: {body}");
    }
    Ok(body)
}

#[derive(Deserialize)]
struct EntriesResp {
    #[serde(default)]
    entries: Vec<SimpleEntry>,
}

#[derive(Deserialize)]
struct SimpleEntry {
    #[serde(rename = "Job")]
    job: Job,
}

#[derive(Deserialize)]
struct Job {
    #[serde(default)]
    name: String,
}

#[derive(Deserialize)]
struct EntryId {
    #[serde(default)]
    entry_id: i64,
}
