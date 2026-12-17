use crate::config;
use crate::db::DtsTaskMeta;
use crate::snapshot::dts_api::core::{api_url, post_json, task_start_path};
use tracing::instrument;

/// 拼 `POST /api/v1/tasks/{task}/start` 的请求体。
///
/// DTS 的 `StartTaskRequest` 把 `sources[].until` 定义成 required：不带位点的
/// 「恢复同步」不能只省掉 `until`（会 400 `property "until" is missing`），
/// 正确做法是整个请求体发 `{}`，连 `sources` 一起不带。
fn start_body(source_name: &str, until: Option<(&str, u64)>) -> serde_json::Value {
    match until {
        None => serde_json::json!({}),
        Some((binlog_file, binlog_pos)) => serde_json::json!({
            "sources": [{
                "source_name": source_name,
                "until": { "binlog_file": binlog_file, "binlog_pos": binlog_pos },
            }],
        }),
    }
}

/// 启动 / 恢复 task，可选指定追到的位点。
///
/// - `until == None`：单纯恢复同步，请求体为 `{}`（对应原生复制的 `START REPLICA`）。
/// - `until == Some((file, pos))`：追到该位点后自动暂停（对应 `START REPLICA UNTIL`），
///   到位后 `stage` 变 `Paused`、`until_synced` 变 `true`。
///
/// 到位与否**不靠这个函数的返回**判断：请求被接受不等于已到位，必须轮询
/// `get_sync_status` 看 `until_synced`。且注意到位后 `error_msg` 也会被写内容，
/// 那是正常完成提示，不是失败。
#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
        until = ?until,
    ),
    err
)]
pub async fn start_task(
    dts_master_addr: &config::model::Address,
    task_meta: &DtsTaskMeta,
    until: Option<(&str, u64)>,
) -> anyhow::Result<()> {
    let url = api_url(dts_master_addr, &task_start_path(&task_meta.task_name));
    let body = start_body(&task_meta.source_name, until);
    post_json(&url, &body).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn start_without_until_sends_empty_body() {
        // until 在 schema 里是 required，只省掉这个字段会 400
        // `property "until" is missing`；不带位点恢复时整个 body 只能是 {}
        assert_eq!(start_body("src_a", None), serde_json::json!({}));
    }

    #[test]
    fn start_with_until_carries_position() {
        assert_eq!(
            start_body("src_a", Some(("binlog.000001", 4))),
            serde_json::json!({
                "sources": [{
                    "source_name": "src_a",
                    "until": { "binlog_file": "binlog.000001", "binlog_pos": 4 }
                }]
            })
        );
    }
}
