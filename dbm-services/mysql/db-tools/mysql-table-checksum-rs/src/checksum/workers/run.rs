use crate::checksum::workers::lead::{WorkerMessage, lead_worker};
use crate::checksum::workers::other::other_worker;
use crate::checksum::workers::source::source_worker;
use crate::db;
use anyhow::Result;
use tokio::sync::broadcast;
use tokio::sync::mpsc::{Receiver, Sender};
pub async fn run_workers(
    source_wc: &mut db::WrapConn,
    lead_wc: &mut db::WrapConn,
    other_wcs: &mut [&mut db::WrapConn],
    db: &str,
    tbl: &str,
    table_column_names: &[String],
    nullable_column_names: &[String],
    checksum_best_index: &db::BestIndex,
) -> Result<()> {
    let source_pool = source_wc.pool.clone();
    let lead_pool = lead_wc.pool.clone();

    let (tx, rx): (Sender<WorkerMessage>, Receiver<WorkerMessage>) =
        tokio::sync::mpsc::channel(100);

    let lead_fut = lead_worker(
        source_pool,
        lead_wc,
        db,
        tbl,
        table_column_names,
        nullable_column_names,
        checksum_best_index,
        tx,
    );

    let (bcast_tx, other_futs) = if other_wcs.is_empty() {
        (None, vec![])
    } else {
        let (tx, _) = broadcast::channel::<WorkerMessage>(1000);
        let mut other_futs = vec![];
        for wc in other_wcs {
            other_futs.push(other_worker(
                wc,
                table_column_names,
                nullable_column_names,
                checksum_best_index,
                tx.subscribe(),
            ))
        }
        (Some(tx), other_futs)
    };

    let source_fut = source_worker(
        lead_pool,
        source_wc,
        table_column_names,
        nullable_column_names,
        checksum_best_index,
        rx,
        bcast_tx,
    );

    tokio::try_join!(
        lead_fut,
        source_fut,
        futures::future::try_join_all(other_futs)
    )?;

    Ok(())
}
