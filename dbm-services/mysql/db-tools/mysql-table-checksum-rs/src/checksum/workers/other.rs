use crate::checksum::nibble::nibble_table;
use crate::checksum::result::write_checksum_result;
use crate::checksum::workers::lead::WorkerMessage;
use crate::{config, db};
use anyhow::Result;
use tokio::sync::broadcast;
use tracing::{error, instrument};

#[instrument(skip_all, fields(host = %wc.host, port = wc.port, db, tbl), ret(level = "debug"))]
pub async fn other_worker(
    wc: &mut db::WrapConn,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
    mut rx: broadcast::Receiver<WorkerMessage>,
) -> Result<()> {
    loop {
        match rx.recv().await {
            Ok(msg) => {
                let (source_cnt, source_crc, source_elapsed) = &msg.result;

                let mut cloned_p = msg.record.clone();

                if config::TABLE_MAP().is_active() {
                    if let Some((m_db, m_tbl)) =
                        config::TABLE_MAP().resolve(&msg.record.db, &msg.record.tbl)
                    {
                        cloned_p.db = m_db;
                        cloned_p.tbl = m_tbl;
                    } else {
                        unreachable!(
                            "can not find `{}`.`{}` in table map",
                            msg.record.db, msg.record.tbl
                        )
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

                match &result {
                    Ok((cnt, crc, _)) => {
                        write_checksum_result(
                            &mut *wc.conn,
                            &msg.record,
                            checksum_best_index,
                            *cnt,
                            *crc,
                            *source_cnt,
                            *source_crc,
                            *source_elapsed,
                        )
                        .await?;
                    }
                    Err(e) => anyhow::bail!("other worker failed: {e:#}"),
                }
            }
            Err(broadcast::error::RecvError::Lagged(n)) => {
                // 故意的
                error!("other worker lagged, skipped {n} messages");
                continue;
            }
            Err(broadcast::error::RecvError::Closed) => break,
        }
    }
    Ok(())
}
