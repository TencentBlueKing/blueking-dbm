use crate::config;
use crate::db::DtsTaskMeta;
use crate::snapshot::dts_api::core::{api_url, post_json, task_stop_path};
use tracing::instrument;

/// 暂停 task：`POST /api/v1/tasks/{task}/stop`，请求体为 `{}`。
///
/// 注意这里**不保证**返回时 task 已经完全停止写入 target —— 接口只回状态码。
/// 对齐流程也不依赖这一点：停完紧接着带 `until` 位点重新 start，再轮询到位点，
/// 真正的「停在哪个位点」由 `until_synced` 确认。
#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
    ),
    err
)]
pub async fn stop_task(
    dts_master_addr: &config::model::Address,
    task_meta: &DtsTaskMeta,
) -> anyhow::Result<()> {
    let url = api_url(dts_master_addr, &task_stop_path(&task_meta.task_name));
    post_json(&url, &serde_json::json!({})).await
}
