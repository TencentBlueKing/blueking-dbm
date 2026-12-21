mod checksum_config;
mod list_instance_info;

pub use checksum_config::{ChecksumConfig, ChecksumFilterConfig, checksum_config};
pub use list_instance_info::{Endpoint, InstanceInfo, list_instance_info};

use anyhow::{Context, Result};
use reqwest::Client;
use serde::de::DeserializeOwned;
use std::time::Duration;
use tracing::warn;

const BASE: &str = "/apis/proxypass/reverse_api";

async fn get<T: DeserializeOwned>(
    bk_cloud_id: u64,
    nginx_addrs: &[String],
    ep: &str,
    ports: &[u64],
) -> Result<T> {
    if nginx_addrs.is_empty() {
        anyhow::bail!("empty nginx_addrs");
    }

    let client = Client::builder().timeout(Duration::from_secs(60)).build()?;

    let mut last_err = None;
    for (i, raw_addr) in nginx_addrs.iter().enumerate() {
        let addr = match normalize_addr(raw_addr) {
            Ok(addr) => addr,
            Err(e) => {
                warn!("bad nginx addr {raw_addr}: {e:#}");
                last_err = Some(e);
                continue;
            }
        };
        let mut url = format!("http://{addr}{BASE}/{ep}/?bk_cloud_id={bk_cloud_id}");
        for port in ports {
            url.push_str(&format!("&port={port}"));
        }
        match get_impl::<T>(&client, &url).await {
            Ok(v) => return Ok(v),
            Err(e) => {
                warn!("GET {url} failed: {e:#}");
                last_err = Some(e);
                if i + 1 < nginx_addrs.len() {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
            }
        }
    }
    Err(last_err.unwrap_or_else(|| anyhow::anyhow!("no nginx addr")))
}

/// 支持 `ip:port` 和 `bk_cloud_id:ip:port`，统一成 `ip:port`。
fn normalize_addr(raw: &str) -> Result<String> {
    let raw = raw.trim();
    let sp: Vec<&str> = raw.split(':').collect();
    let (ip, port) = match sp.as_slice() {
        [ip, port] => (*ip, *port),
        [cid, ip, port] => {
            cid.parse::<u64>()
                .with_context(|| format!("bad bk_cloud_id in nginx addr {raw}"))?;
            (*ip, *port)
        }
        _ => anyhow::bail!("bad nginx addr {raw}"),
    };
    port.parse::<u16>()
        .with_context(|| format!("bad port in nginx addr {raw}"))?;
    Ok(format!("{ip}:{port}"))
}

async fn get_impl<T: DeserializeOwned>(client: &Client, url: &str) -> Result<T> {
    let resp = client
        .get(url)
        .send()
        .await
        .with_context(|| format!("GET {url}"))?;
    let status = resp.status();
    let body = resp
        .text()
        .await
        .with_context(|| format!("read body of {url}"))?;
    if !status.is_success() {
        anyhow::bail!("http {status}: {body}");
    }

    let envelope: Envelope =
        serde_json::from_str(&body).with_context(|| format!("bad body from {url}: {body}"))?;
    if !envelope.result {
        anyhow::bail!(
            "api failed: code = {}, message = {}, body = {body}",
            envelope.code,
            envelope.message
        )
    }
    serde_json::from_value(envelope.data.unwrap_or(serde_json::Value::Null))
        .with_context(|| format!("bad data from {url}"))
}

#[derive(serde::Deserialize)]
struct Envelope {
    result: bool,
    #[serde(default)]
    code: i64,
    #[serde(default)]
    message: String,
    data: Option<serde_json::Value>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_addr_with_and_without_cloud_id() {
        assert_eq!(
            normalize_addr("192.168.0.1:8080").unwrap(),
            "192.168.0.1:8080"
        );
        assert_eq!(
            normalize_addr("0:192.168.221.129:14444").unwrap(),
            "192.168.221.129:14444"
        );
    }
}
