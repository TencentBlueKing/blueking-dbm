use crate::cancel::cancel_token;
use crate::checksum::by_table::{checksum_tbl, update_table_plan};
use crate::checksum::result::write_table_skipped;
use crate::{config, db, plan, snapshot};
use anyhow::Result;
use sqlx::{AssertSqlSafe, Row};
use tracing::{debug, error, instrument, warn};

#[instrument(skip_all, fields(db = plan_db), ret(level = "debug"))]
pub async fn checksum_db(
    source_wp: &db::WrapPool,
    lead_wp: &db::WrapPool,
    other_target_wps: &[db::WrapPool],
    plan_db: &str,
) -> Result<()> {
    let tbl_name = &config::CHECKSUM_CONFIG().workspace.chunk_iter_tbl;
    let rows = sqlx::query(AssertSqlSafe(format!(
        "SELECT DISTINCT tbl FROM \"{tbl_name}\" WHERE status IN (?, ?) AND db = ? \
         ORDER BY CASE status WHEN 'doing' THEN 0 ELSE 1 END, tbl"
    )))
    .bind(plan::ChunkStatus::Doing)
    .bind(plan::ChunkStatus::Pending)
    .bind(plan_db)
    .fetch_all(config::SQLITE_POOL())
    .await
    .inspect(|_| debug!("query `{plan_db}` table names from sqlite chunk_iter success"))
    .inspect_err(|e| error!("query `{plan_db}` table names from sqlite chunk_iter failed: {e}"))?;

    let mut source_wc = source_wp.get_wcs().await?;
    let mut lead_target_wc = lead_wp.get_wcs().await?;
    let mut other_target_wcs = vec![];
    for pool in other_target_wps {
        other_target_wcs.push(pool.get_wcs().await?)
    }

    let mut snapshot_start_at = tokio::time::Instant::now();
    let mut re_align_interval = tokio::time::Duration::from_secs(0);

    if config::CHECKSUM_CONFIG().synced {
        snapshot_start_at =
            snapshot::align_snapshot(&mut source_wc, &mut lead_target_wc, &mut other_target_wcs)
                .await?;
        re_align_interval = config::CHECKSUM_CONFIG().align_snapshot.re_align_interval;
    }

    for row in rows {
        if cancel_token().is_cancelled() {
            if config::CHECKSUM_CONFIG().synced {
                let _ = snapshot::release_snapshot(
                    &mut source_wc,
                    &mut lead_target_wc,
                    &mut other_target_wcs,
                )
                .await;
            }
            return Ok(());
        }

        if config::CHECKSUM_CONFIG().synced && snapshot_start_at.elapsed() >= re_align_interval {
            snapshot::release_snapshot(&mut source_wc, &mut lead_target_wc, &mut other_target_wcs)
                .await?;
            snapshot_start_at = snapshot::align_snapshot(
                &mut source_wc,
                &mut lead_target_wc,
                &mut other_target_wcs,
            )
            .await?;
        }

        let tbl: String = row.get(0);

        let r = checksum_tbl(
            &mut source_wc,
            &mut lead_target_wc,
            &mut other_target_wcs,
            plan_db,
            tbl.as_str(),
        )
        .await;

        if let Err(e) = r {
            let Some(kind) = db::table_unusable(&e) else {
                return Err(e);
            };
            skip_unusable_table(
                source_wp,
                lead_wp,
                other_target_wps,
                plan_db,
                &tbl,
                kind,
                &e,
            )
            .await?;
        }
    }
    if config::CHECKSUM_CONFIG().synced {
        let _ =
            snapshot::release_snapshot(&mut source_wc, &mut lead_target_wc, &mut other_target_wcs)
                .await;
    }
    Ok(())
}

/// 单表不可用（被 DROP / ALTER / 引擎读不了）：标记为 skip，本轮继续跑其它表。
///
/// 类别见 [`db::TableUnusable`]。这类错误只影响一张表，若让它们一路 `?` 到 `main`，
/// 进程退出后进度仍停在 pending/doing，resume 会不停撞同一张表，配合上层重试就是死循环，
/// 而且后面几千张表永远轮不到。
///
/// 顺序有意为之：**先写结果表**。结果表（`workspace.db`.`workspace.result_tbl`）一旦写不进去
/// （被删、磁盘满、权限丢了），这里会直接报错上抛，避免把实例级故障误判成「每张表都被跳过」。
async fn skip_unusable_table(
    source_wp: &db::WrapPool,
    lead_wp: &db::WrapPool,
    other_target_wps: &[db::WrapPool],
    db: &str,
    tbl: &str,
    kind: db::TableUnusable,
    e: &anyhow::Error,
) -> Result<()> {
    let errno = db::mysql_errno(e).unwrap_or_default();
    let (reason, remark) = match kind {
        db::TableUnusable::Missing => (
            plan::SkipReason::NoTableStatus,
            "table dropped during checksum",
        ),
        db::TableUnusable::Changed => (
            plan::SkipReason::NoTableStatus,
            "table definition changed during checksum",
        ),
        db::TableUnusable::Unreadable => (
            plan::SkipReason::TableUnreadable,
            "table unreadable during checksum",
        ),
    };
    let remark = format!("{remark} (errno {errno})");
    warn!("`{db}`.`{tbl}` {remark}, mark as skip: {e:#}");

    write_table_skipped(&source_wp.pool, db, tbl, &reason).await?;
    write_table_skipped(&lead_wp.pool, db, tbl, &reason).await?;
    for wp in other_target_wps {
        write_table_skipped(&wp.pool, db, tbl, &reason).await?;
    }

    update_table_plan(db, tbl, plan::ChunkStatus::Skip, reason, &remark).await?;
    Ok(())
}
