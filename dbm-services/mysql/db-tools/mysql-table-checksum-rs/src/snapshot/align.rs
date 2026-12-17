//! 一致性快照对齐：source 与各 target 对齐到同一个位点后各开一个快照。
//!
//! - 本文件：对外入口 `align_snapshot`，只做重试与连接重建
//! - `flow`：一轮对齐的编排（停同步 → source 快照 → 各 target 对齐）+ 失败兜底
//! - `take_snapshot`：一致性快照的获取（FTWRL / 位点 / CONSISTENT SNAPSHOT）
//! - `sync`：target 同步控制的三个动作（停 / 追位点 / 恢复），
//!   其下 `sync/mysql` 与 `sync/dts` 是两套后端实现

use crate::db;
use anyhow::Result;
use std::time::Duration;
use tracing::{instrument, warn};

mod flow;
mod sync;
mod take_snapshot;

/// 对齐失败的最大尝试次数（含首轮）
const MAX_ATTEMPTS: u32 = 5;

/// 对齐 source 与各 target 的一致性快照。
///
/// 下层失败时已自动清理现场：`KILL` 掉 source 与 target 的快照连接，并把从库
/// `START SLAVE` 拉回来。因此这里只需重建连接后重试即可，退避 1s → 3s → 9s → 10s（封顶）。
///
/// FTWRL 超时绝大多数是瞬时 MDL 冲突，重试可避免一次抖动就让整个任务作废。
#[instrument(
    skip_all,
    fields(source_host = %source_wc.host, source_port = source_wc.port),
    ret(level = "debug"),
    err
)]
pub async fn align_snapshot(
    source_wc: &mut db::WrapConn,
    lead_target_wc: &mut db::WrapConn,
    other_target_wcs: &mut [db::WrapConn],
) -> Result<tokio::time::Instant> {
    let mut backoff = Duration::from_secs(1);
    for attempt in 1..=MAX_ATTEMPTS {
        match flow::attempt_align(source_wc, lead_target_wc, other_target_wcs).await {
            Ok(t) => return Ok(t),
            Err(e) if attempt == MAX_ATTEMPTS => {
                anyhow::bail!("align snapshot failed after {attempt} attempts: {e:#}")
            }
            Err(e) => {
                warn!(
                    "align snapshot attempt {attempt}/{MAX_ATTEMPTS} failed: {e:#}, retry in {backoff:?}"
                );
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 3).min(Duration::from_secs(10));

                source_wc.reconnect().await?;
                lead_target_wc.reconnect().await?;
                for wc in other_target_wcs.iter_mut() {
                    wc.reconnect().await?;
                }
            }
        }
    }
    unreachable!()
}
