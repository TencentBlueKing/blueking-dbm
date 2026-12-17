use crate::cancel::cancel_token;
use crate::checksum::nibble::nibble_table;
use crate::{config, db, plan};
use anyhow::Result;
use sqlx::{MySql, Pool};
use std::time::Duration;
use tokio::sync::mpsc::Sender;
use tracing::instrument;

#[derive(Clone, Debug)]
pub struct WorkerMessage {
    pub record: plan::ChunkPlanRecord,
    pub result: (i64, u64, Duration),
}

/// standby slave 端的校验 worker。
///
/// 逐个执行 chunk plan，不做 re-split（re_split = None）
/// 校验结果（含 cnt/crc/耗时）通过 channel 发送给 master_worker
#[instrument(skip_all, fields(host = %wc.host, port = wc.port, db, tbl), ret(level = "debug"))]
pub async fn lead_worker(
    source_pool: Pool<MySql>,
    wc: &mut db::WrapConn,
    db: &str,
    tbl: &str,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
    tx: Sender<WorkerMessage>,
) -> Result<()> {
    let mut tbl_iter = plan::TableChunkIter::load(config::SQLITE_POOL(), db, tbl).await?;
    while let Some(p) = tbl_iter.next(&source_pool, checksum_best_index).await? {
        if cancel_token().is_cancelled() {
            return Ok(());
        }

        let mut cloned_p = p.clone();

        if config::TABLE_MAP().is_active() {
            if let Some((m_db, m_tbl)) = config::TABLE_MAP().resolve(&p.db, &p.tbl) {
                cloned_p.db = m_db;
                cloned_p.tbl = m_tbl;
            } else {
                unreachable!("can not find `{}`.`{}` in table map", p.db, p.tbl)
            }
        }

        let result = nibble_table(
            &mut wc.conn,
            &cloned_p,
            table_column_names,
            nullable_column_names,
            checksum_best_index,
            None,
        )
        .await;

        match result {
            Ok((cnt, crc, elapsed)) => {
                if tx
                    .send(WorkerMessage {
                        record: p.clone(),
                        result: (cnt, crc, elapsed),
                    })
                    .await
                    .is_err()
                {
                    return Ok(());
                }
            }
            Err(e) => anyhow::bail!("lead worker failed: {e:#}"),
        };
    }

    Ok(())
}
