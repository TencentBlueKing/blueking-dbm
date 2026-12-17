use crate::checksum::nibble::nibble_table;
use crate::checksum::report::DONE_COUNT;
use crate::checksum::result::write_checksum_result;
use crate::checksum::workers::lead::WorkerMessage;
use crate::plan::TableChunkIter;
use crate::{config, db, throttle};
use anyhow::Result;
use sqlx::{MySql, Pool};
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};
use tokio::sync::broadcast;
use tokio::sync::mpsc::Receiver;
use tracing::{debug, info, instrument};

/// info 级进度日志的最小间隔。
///
/// 太小会把日志刷成流水账，太大又回到长时间静默；30s 是「看一眼就知道还在动、
/// 又不会淹没其它信息」的折中。
const PROGRESS_INTERVAL: Duration = Duration::from_secs(30);

#[instrument(skip_all, fields(host = %wc.host, port = wc.port, db, tbl), ret(level = "debug"))]
pub async fn source_worker(
    lead_pool: Pool<MySql>,
    wc: &mut db::WrapConn,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
    mut rx: Receiver<WorkerMessage>,
    bcast_tx: Option<broadcast::Sender<WorkerMessage>>,
) -> Result<()> {
    // 大表单表就要跑几十分钟，info 级必须周期性给出「还在动」的证据。
    // 按时间节流而不是按 chunk 数：行宽差 20 倍，chunk 大小差很多。
    let mut last_progress = Instant::now();
    while let Some(msg) = rx.recv().await {
        let _permit = throttle::acquire().await?;

        debug!("lead checksum result: {:?}", msg);

        let (lead_cnt, lead_crc, lead_elapsed) = &msg.result;
        let re_split = compute_re_split(
            *lead_elapsed,
            config::CHECKSUM_CONFIG().re_split,
            config::CHECKSUM_CONFIG().re_split_factor,
            msg.record.chunk_rows,
        );

        let result = nibble_table(
            &mut wc.conn,
            &msg.record,
            table_column_names,
            nullable_column_names,
            checksum_best_index,
            re_split,
        )
        .await;

        match &result {
            Ok((cnt, crc, elapsed)) => {
                write_checksum_result(
                    &lead_pool,
                    &msg.record,
                    checksum_best_index,
                    *lead_cnt,
                    *lead_crc,
                    *cnt,
                    *crc,
                    *elapsed,
                )
                .await?;
                DONE_COUNT.fetch_add(1, Ordering::Relaxed);

                TableChunkIter::advance(config::SQLITE_POOL(), &msg.record).await?;

                if last_progress.elapsed() >= PROGRESS_INTERVAL {
                    info!(
                        "`{}`.`{}` chunk {}: {} rows in {:.2}s, {} chunks done this run",
                        msg.record.db,
                        msg.record.tbl,
                        msg.record.chunk_no,
                        cnt,
                        elapsed.as_secs_f64(),
                        DONE_COUNT.load(Ordering::Relaxed)
                    );
                    last_progress = Instant::now();
                }

                if let Some(bcast_tx) = &bcast_tx {
                    if bcast_tx
                        .send(WorkerMessage {
                            record: msg.record.clone(),
                            result: (*cnt, *crc, *elapsed),
                        })
                        .is_err()
                    {
                        // 其实我也不知道这里感知对端要干啥, 占位吧 todo
                    }
                }
            }
            Err(e) => anyhow::bail!("source worker failed: {e:#}"),
        }
    }

    Ok(())
}

/// 根据 lead 端单个 chunk 的耗时决定 source 端的拆分份数。
///
/// - `elapsed <= threshold`：不拆分，返回 `None`
/// - 否则 `base = ceil(elapsed / threshold)`，份数 = `ceil(base * factor)`
/// - 份数不超过 `chunk_rows`（保证每份至少 1 行），且仍需 > 1 份才生效
fn compute_re_split(
    elapsed: Duration,
    threshold: Duration,
    factor: f64,
    chunk_rows: i64,
) -> Option<i128> {
    let base = (elapsed.as_secs_f64() / threshold.as_secs_f64()).ceil() as i128;
    let n = if base > 1 {
        (base as f64 * factor).ceil() as i128
    } else {
        1
    };
    let n = n.min(chunk_rows.max(1) as i128);
    (n > 1).then_some(n)
}

#[cfg(test)]
mod tests {
    use super::compute_re_split;
    use std::time::Duration;

    const THRESHOLD: Duration = Duration::from_millis(500);
    const FACTOR: f64 = 1.5;
    const CHUNK_ROWS: i64 = 27_814;

    fn secs(v: f64) -> Duration {
        Duration::from_secs_f64(v)
    }

    #[test]
    fn no_split_within_threshold() {
        assert_eq!(
            compute_re_split(secs(0.3), THRESHOLD, FACTOR, CHUNK_ROWS),
            None
        );
    }

    #[test]
    fn no_split_when_exactly_at_threshold() {
        assert_eq!(
            compute_re_split(THRESHOLD, THRESHOLD, FACTOR, CHUNK_ROWS),
            None
        );
    }

    #[test]
    fn splits_when_threshold_exceeded() {
        // 0.66s / 0.5s = 1.32 → base 2 → ceil(2 * 1.5) = 3
        assert_eq!(
            compute_re_split(secs(0.66), THRESHOLD, FACTOR, CHUNK_ROWS),
            Some(3)
        );
    }

    #[test]
    fn factor_is_applied_to_base() {
        // 以下耗时取自线上日志的 lead 侧实测值
        // 1.9435s / 0.5s = 3.887 → base 4 → ceil(4 * 1.5) = 6
        assert_eq!(
            compute_re_split(secs(1.9435), THRESHOLD, FACTOR, CHUNK_ROWS),
            Some(6)
        );
        // 2.2759s / 0.5s = 4.5518 → base 5 → ceil(5 * 1.5) = 8
        assert_eq!(
            compute_re_split(secs(2.2759), THRESHOLD, FACTOR, CHUNK_ROWS),
            Some(8)
        );
        // 2.1647s / 0.5s = 4.3294 → base 5 → 8
        assert_eq!(
            compute_re_split(secs(2.1647), THRESHOLD, FACTOR, CHUNK_ROWS),
            Some(8)
        );
    }

    #[test]
    fn factor_one_uses_base_count() {
        assert_eq!(
            compute_re_split(secs(1.9435), THRESHOLD, 1.0, CHUNK_ROWS),
            Some(4)
        );
    }

    #[test]
    fn capped_by_chunk_rows() {
        // base = 20 → ceil(20 * 1.5) = 30，但只有 2 行，最多拆成 2 份
        assert_eq!(compute_re_split(secs(10.0), THRESHOLD, FACTOR, 2), Some(2));
    }

    #[test]
    fn single_row_chunk_never_splits() {
        assert_eq!(compute_re_split(secs(10.0), THRESHOLD, FACTOR, 1), None);
    }

    #[test]
    fn zero_chunk_rows_treated_as_one() {
        assert_eq!(compute_re_split(secs(10.0), THRESHOLD, FACTOR, 0), None);
    }

    #[test]
    fn larger_threshold_reduces_splits() {
        let threshold = Duration::from_secs(1);
        // 0.85s 在 1s 阈值下不再拆分
        assert_eq!(compute_re_split(secs(0.85), threshold, FACTOR, 1_969), None);
        // 1.9435s / 1s = 1.9435 → base 2 → ceil(2 * 1.5) = 3
        assert_eq!(
            compute_re_split(secs(1.9435), threshold, FACTOR, CHUNK_ROWS),
            Some(3)
        );
    }
}
