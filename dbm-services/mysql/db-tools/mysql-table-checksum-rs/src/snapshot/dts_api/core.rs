use crate::config;
use anyhow::Context;
use std::sync::LazyLock;
use std::time::Duration;

pub(super) static HTTP: LazyLock<reqwest::Client> = LazyLock::new(|| {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()
        .expect("built dts http client")
});

#[derive(serde::Deserialize)]
pub(super) struct Resp<T> {
    pub data: T,
}

/// DTS 管控接口的版本前缀。接口版本升级时只改这里。
pub(super) const API_V1: &str = "/api/v1";

/// source 列表接口路径。
pub(super) const PATH_SOURCES: &str = "/sources";

/// task 列表接口路径。
pub(super) const PATH_TASKS: &str = "/tasks";

/// 拼出 DTS 管控接口的完整 URL。
///
/// 协议与主机格式集中在这一个函数里：将来换 https 只动这里，不用逐个调用点找。
pub(super) fn api_url(addr: &config::model::Address, path: &str) -> String {
    format!("http://{}:{}{API_V1}{path}", addr.host, addr.port)
}

/// 单个任务的同步状态路径：`/api/v1/tasks/{task}/status`。
pub(super) fn task_status_path(task: &str) -> String {
    format!("{PATH_TASKS}/{task}/status")
}

/// 暂停任务的路径：`/api/v1/tasks/{task}/stop`。
pub(super) fn task_stop_path(task: &str) -> String {
    format!("{PATH_TASKS}/{task}/stop")
}

/// 启动（或带位点启动）任务的路径：`/api/v1/tasks/{task}/start`。
pub(super) fn task_start_path(task: &str) -> String {
    format!("{PATH_TASKS}/{task}/start")
}

/// 控制类接口的统一 POST。
///
/// DTS 的控制接口只保证 HTTP 状态码，响应体可能是空、`{"result":true}` 或错误说明，
/// 形状不稳定，所以这里不反序列化；非 2xx 时把响应体塞进错误信息，否则只剩一个
/// `400 Bad Request`，排查时完全看不出是被谁拒绝的。
pub(super) async fn post_json(url: &str, body: &impl serde::Serialize) -> anyhow::Result<()> {
    let resp = HTTP
        .post(url)
        .json(body)
        .send()
        .await
        .with_context(|| format!("send dts request failed: POST {url}"))?;

    let status = resp.status();
    let body = resp.text().await.unwrap_or_default();
    if !status.is_success() {
        anyhow::bail!("dts returned {status}: POST {url}: {}", body.trim());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dts_addr() -> config::model::Address {
        config::model::Address {
            host: "192.168.1.3".to_string(),
            port: 18301,
        }
    }

    #[test]
    fn api_url_pins_scheme_port_and_version_prefix() {
        assert_eq!(
            api_url(&dts_addr(), PATH_TASKS),
            "http://192.168.1.3:18301/api/v1/tasks"
        );
        assert_eq!(
            api_url(&dts_addr(), PATH_SOURCES),
            "http://192.168.1.3:18301/api/v1/sources"
        );
    }

    #[test]
    fn task_paths_hang_under_tasks() {
        assert_eq!(task_status_path("t1"), "/tasks/t1/status");
        assert_eq!(task_stop_path("t1"), "/tasks/t1/stop");
        assert_eq!(task_start_path("t1"), "/tasks/t1/start");
    }

    #[test]
    fn task_path_joins_into_full_url() {
        assert_eq!(
            api_url(&dts_addr(), &task_start_path("t1")),
            "http://192.168.1.3:18301/api/v1/tasks/t1/start"
        );
        assert_eq!(
            api_url(&dts_addr(), &task_status_path("t1")),
            "http://192.168.1.3:18301/api/v1/tasks/t1/status"
        );
    }
}
