use crate::{config, db};
use anyhow::Result;
use futures::future::join_all;
use tracing::{error, instrument};

#[instrument(skip_all, fields(source_host = %source_wc.host, source_port = source_wc.port), ret(level = "debug"), err)]
pub async fn release_snapshot(
    source_wc: &mut db::WrapConn,
    lead_target_wc: &mut db::WrapConn,
    other_target_wcs: &mut [db::WrapConn],
) -> Result<()> {
    let mut all_wcs = vec![source_wc, lead_target_wc];
    all_wcs.extend(other_target_wcs.iter_mut());

    let results = join_all(all_wcs.into_iter().map(|x| do_release(x))).await;
    let mut errors = vec![];
    for r in results {
        if let Err(e) = r {
            error!("release_snapshot failed on one connection: {e:#}");
            errors.push(e);
        }
    }
    if let Some(first) = errors.into_iter().next() {
        return Err(first);
    }
    Ok(())
}
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
async fn do_release(wc: &mut db::WrapConn) -> Result<()> {
    tokio::time::timeout(
        config::CHECKSUM_CONFIG().align_snapshot.commit_timeout,
        async {
            sqlx::query("COMMIT").execute(&mut *wc.conn).await?;
            Ok::<(), anyhow::Error>(())
        },
    )
    .await??;

    Ok(())
}
