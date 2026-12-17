use crate::config;
use crate::db::DtsTaskMeta;
use crate::snapshot::dts_api::core::{HTTP, Resp, api_url, task_status_path};
use anyhow::Context;
use tracing::instrument;

/// `GET /api/v1/tasks/{task}/status` 返回的单条任务状态。
///
/// 只声明快照对齐用得上的字段，`worker_name` / `recent_tps` / `total_events`
/// 等一律忽略，避免结构体跟着接口膨胀。
#[derive(serde::Deserialize)]
pub struct SyncStatusEntry {
    /// 任务名，与 `/api/v1/tasks` 里的 `name` 一致。
    pub name: String,
    /// 来源标识，与 `/api/v1/sources` 里的 `source_name` 一致。
    pub source_name: String,
    /// 任务阶段：正常同步为 `Running`，追到 until 位点后为 `Paused`。
    pub stage: String,
    /// 任务级错误或提示信息。
    ///
    /// 注意：「同步到 until 位点后暂停」也会写进这里（同时 `stage` 变 `Paused`），
    /// 那是正常完成而非失败 —— 判断成功要以 `until_synced` 为准，不能看这个字段。
    #[serde(default)]
    pub error_msg: Option<String>,
    pub sync_status: SyncStatusDetail,
}

#[derive(serde::Deserialize)]
pub struct SyncStatusDetail {
    /// 源端当前位点，形如 `(binlog20000.000956, 158373377)`。
    pub master_binlog: String,
    /// 已同步位点，形如 `(binlog20000|000001.000956, 158373377)`。
    /// 前半段可能带 `目录|` 前缀，取真实文件名要看 `|` 之后的部分。
    pub syncer_binlog: String,
    /// 曾经要求追到的目标位点，未设置时为空串。
    /// 形如 `(binlog20000.000956, 158374195)`，不带 `|` 前缀。
    pub until_binlog: String,
    /// 落后源端的秒数，0 表示已追平。
    pub seconds_behind_master: u64,
    /// DTS 认为已同步完成（全量阶段结束、进入增量）。
    pub synced: bool,
    /// 是否到达 `until_binlog` 指定的位点后停止。
    pub until_synced: bool,
}

impl SyncStatusDetail {
    /// 把 `(file, pos)` 形式的位点字符串拆成两段。
    ///
    /// 接口返回的是拼好的人类可读串，不是结构化字段，所以只能自己解析：
    /// - `(binlog20000.000956, 158373377)` → `("binlog20000.000956", 158373377)`
    /// - `(binlog20000|000001.000956, 158373377)` → `("binlog20000.000956", 158373377)`
    ///
    /// 第二种是 DTS 内部重命名后的形式，见 [`real_binlog_name`]。
    ///
    /// 空串（全量阶段尚未产生位点）返回 `None`，由调用方决定是等待还是报错。
    pub fn parse_position(raw: &str) -> Option<(String, u64)> {
        let inner = raw.trim().strip_prefix('(')?.strip_suffix(')')?;
        // 用 rsplit：文件名里理论上不含逗号，但位点串前后可能有空格
        let (file, pos) = inner.rsplit_once(',')?;
        let file = real_binlog_name(file.trim());
        let pos = pos.trim().parse::<u64>().ok()?;
        Some((file, pos))
    }

    /// 源端位点。
    pub fn master_position(&self) -> Option<(String, u64)> {
        Self::parse_position(&self.master_binlog)
    }

    /// 已同步位点。
    pub fn syncer_position(&self) -> Option<(String, u64)> {
        Self::parse_position(&self.syncer_binlog)
    }

    /// 要求追到的目标位点，未设置时返回 `None`。
    pub fn until_position(&self) -> Option<(String, u64)> {
        Self::parse_position(&self.until_binlog)
    }
}

/// 还原 DTS 改写过的 binlog 文件名。
///
/// DTS 内部会重命名 binlog：`binlog20000|000001.000956` 里的 `|000001` 只是它自己的
/// 序号，真实文件名是「竖线左边」+「点号及之后」，即 `binlog20000.000956`，
/// 与 source 侧 `SHOW MASTER STATUS` 给出的名字一致，因此可以直接比较。
///
/// 没有竖线时原样返回。竖线右侧没有点号时（理论上不会出现）退回右侧整段。
fn real_binlog_name(raw: &str) -> String {
    let Some((dir, renamed)) = raw.split_once('|') else {
        return raw.to_string();
    };
    match renamed.rfind('.') {
        Some(idx) => format!("{dir}{}", &renamed[idx..]),
        None => renamed.to_string(),
    }
}

/// 查询指定任务当前的同步状态。
///
/// 用 `task_name` + `source_name` 双条件匹配：同一个源可能挂多条 task，
/// 只按任务名匹配在极端情况下仍可能撞车。
#[instrument(
    skip_all,
    fields(
        dts_host = %dts_master_addr.host,
        dts_port = dts_master_addr.port,
        task = %task_meta.task_name,
    ),
    err
)]
pub async fn get_sync_status(
    dts_master_addr: &config::model::Address,
    task_meta: &DtsTaskMeta,
) -> anyhow::Result<SyncStatusEntry> {
    let url = api_url(dts_master_addr, &task_status_path(&task_meta.task_name));

    let resp = HTTP
        .get(&url)
        .send()
        .await
        .with_context(|| format!("send dts request failed: GET {url}"))?
        .error_for_status()
        .with_context(|| format!("dts returned an error status: GET {url}"))?;

    let entries = resp
        .json::<Resp<Vec<SyncStatusEntry>>>()
        .await
        .with_context(|| format!("decode dts response failed: GET {url}"))?
        .data;

    let mut matched = entries
        .into_iter()
        .filter(|e| e.name == task_meta.task_name && e.source_name == task_meta.source_name);

    let Some(entry) = matched.next() else {
        anyhow::bail!(
            "no dts sync status on {}:{} for task {} (source {})",
            dts_master_addr.host,
            dts_master_addr.port,
            task_meta.task_name,
            task_meta.source_name
        );
    };

    if let Some(extra) = matched.next() {
        anyhow::bail!(
            "duplicated dts sync status on {}:{} for task {} (source {}), also got {}",
            dts_master_addr.host,
            dts_master_addr.port,
            task_meta.task_name,
            task_meta.source_name,
            extra.name
        );
    }

    Ok(entry)
}

#[cfg(test)]
mod tests {
    use super::*;

    // ── parse_position ──────────────────────────────────────────

    #[test]
    fn parse_position_plain() {
        assert_eq!(
            SyncStatusDetail::parse_position("(binlog20000.000956, 158373377)"),
            Some(("binlog20000.000956".to_string(), 158373377))
        );
    }

    #[test]
    fn parse_position_strips_dts_rename_prefix() {
        // 带 `|` 前缀时必须还原成 source 侧 SHOW MASTER STATUS 的同形名字，
        // 否则 wait_caught_up 里 `syncer_file == log_file` 永远不成立，只能等满超时
        assert_eq!(
            SyncStatusDetail::parse_position("(binlog20000|000001.000956, 158373377)"),
            Some(("binlog20000.000956".to_string(), 158373377))
        );
    }

    #[test]
    fn parse_position_tolerates_surrounding_spaces() {
        assert_eq!(
            SyncStatusDetail::parse_position("  ( binlog.000001 , 4 )  "),
            Some(("binlog.000001".to_string(), 4))
        );
    }

    #[test]
    fn parse_position_rejects_incomplete_forms() {
        // 空串：全量阶段还没有位点
        assert_eq!(SyncStatusDetail::parse_position(""), None);
        // 缺括号
        assert_eq!(SyncStatusDetail::parse_position("binlog.000001, 4"), None);
        // 缺逗号
        assert_eq!(SyncStatusDetail::parse_position("(binlog.000001)"), None);
        // 位点不是数字
        assert_eq!(
            SyncStatusDetail::parse_position("(binlog.000001, abc)"),
            None
        );
    }

    // ── real_binlog_name ────────────────────────────────────────

    #[test]
    fn real_binlog_name_without_pipe_is_unchanged() {
        assert_eq!(real_binlog_name("binlog.000001"), "binlog.000001");
    }

    #[test]
    fn real_binlog_name_keeps_left_part_and_extension() {
        assert_eq!(
            real_binlog_name("binlog20000|000001.000956"),
            "binlog20000.000956"
        );
        assert_eq!(
            real_binlog_name("binlog10000|000123.000001"),
            "binlog10000.000001"
        );
    }

    #[test]
    fn real_binlog_name_falls_back_to_right_part_without_dot() {
        assert_eq!(real_binlog_name("dir|000001"), "000001");
    }

    // ── 反序列化 ────────────────────────────────────────────────

    const RESPONSE: &str = r#"{
        "name": "task_a",
        "source_name": "src_a",
        "stage": "Paused",
        "error_msg": "reached until position",
        "sync_status": {
            "master_binlog": "(binlog20000.000960, 158374500)",
            "syncer_binlog": "(binlog20000|000001.000956, 158373377)",
            "until_binlog": "(binlog20000.000956, 158373377)",
            "seconds_behind_master": 0,
            "synced": true,
            "until_synced": true
        }
    }"#;

    #[test]
    fn entry_decodes_real_response() {
        let entry: SyncStatusEntry = serde_json::from_str(RESPONSE).unwrap();

        assert_eq!(entry.name, "task_a");
        assert_eq!(entry.source_name, "src_a");
        assert_eq!(entry.stage, "Paused");
        // 到位后接口也会写 error_msg，这是正常完成提示，不能当失败判据
        assert_eq!(entry.error_msg.as_deref(), Some("reached until position"));

        assert_eq!(
            entry.sync_status.master_position(),
            Some(("binlog20000.000960".to_string(), 158374500))
        );
        assert_eq!(
            entry.sync_status.syncer_position(),
            Some(("binlog20000.000956".to_string(), 158373377))
        );
        assert_eq!(
            entry.sync_status.until_position(),
            Some(("binlog20000.000956".to_string(), 158373377))
        );
        assert!(entry.sync_status.until_synced);
    }

    #[test]
    fn entry_without_error_msg_decodes_to_none() {
        let raw = RESPONSE.replace(",\n        \"error_msg\": \"reached until position\"", "");
        let entry: SyncStatusEntry = serde_json::from_str(&raw).unwrap();
        assert!(entry.error_msg.is_none());
    }

    #[test]
    fn empty_positions_decode_to_none() {
        // 全量阶段 / 未设置 until 时接口给空串
        let detail: SyncStatusDetail = serde_json::from_str(
            r#"{
                "master_binlog": "",
                "syncer_binlog": "(binlog.000001, 4)",
                "until_binlog": "",
                "seconds_behind_master": 12,
                "synced": false,
                "until_synced": false
            }"#,
        )
        .unwrap();

        assert_eq!(detail.master_position(), None);
        assert_eq!(detail.until_position(), None);
        assert_eq!(
            detail.syncer_position(),
            Some(("binlog.000001".to_string(), 4))
        );
    }
}
