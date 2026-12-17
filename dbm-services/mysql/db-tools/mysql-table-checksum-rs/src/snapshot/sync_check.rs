use crate::db;
use crate::db::Dialect;
use crate::snapshot::dts_api;
use sqlx::Row;
use tracing::{info, instrument};

/// 确认每个 target 的同步关系健康。
///
/// 分派依据是 **target 自身**的 `dts_master_addr` 和 `dialect`，不是 source 的版本：
/// 按 source 版本选实现时，「8.0 源 + 5.7 目标」会给目标端发它不认识的 REPLICA
/// 语法，`SHOW REPLICA STATUS` 直接 1064。
///
/// 错误逐个收集后一起报告：只报第一个会让多 target 场景反复试错。
#[instrument(
    skip_all,
    fields(source_host = %source_wp.host, source_port = source_wp.port),
    ret(level = "debug"),
    err
)]
pub async fn confirm_sync(
    source_wp: &db::WrapPool,
    target_wps: &[&db::WrapPool],
) -> anyhow::Result<()> {
    let mut errors: Vec<String> = Vec::new();

    for tp in target_wps {
        let r = match (tp.dts_master_addr.as_ref(), tp.dialect) {
            (Some(_), _) => confirm_dts_sync(source_wp, tp).await,
            (None, Dialect::MySQL57) => confirm_mysql_57(source_wp, tp).await,
            (None, Dialect::MySQL80) => confirm_mysql_80(source_wp, tp).await,
        };
        if let Err(e) = r {
            // {e:#} 保留 anyhow 的 context 链（哪个 URL、哪一步失败）；
            // to_string() 会把 dts_api 里加的定位信息全部压掉
            errors.push(format!("{e:#}"));
        }
    }

    if errors.is_empty() {
        Ok(())
    } else {
        anyhow::bail!(
            "sync check failed for {} target(s):\n  {}",
            errors.len(),
            errors.join("\n  ")
        )
    }
}

#[instrument(
    skip_all,
    fields(
        source_host = %source_wp.host,
        source_port = source_wp.port,
        target_host = %target_wp.host,
        target_port = target_wp.port,
    ),
    ret(level = "debug"),
    err
)]
async fn confirm_dts_sync(
    source_wp: &db::WrapPool,
    target_wp: &db::WrapPool,
) -> anyhow::Result<()> {
    let Some(dts_master_addr) = target_wp.dts_master_addr.as_ref() else {
        anyhow::bail!(
            "{}:{} has no dts_master_addr configured, cannot verify dts sync",
            target_wp.host,
            target_wp.port
        );
    };
    let Some(task_meta) = target_wp.dts_task.as_ref() else {
        anyhow::bail!(
            "{}:{} syncs via dts {}:{} but no task was resolved for source {}:{}, \
             resolve_dts_meta must run before the sync check",
            target_wp.host,
            target_wp.port,
            dts_master_addr.host,
            dts_master_addr.port,
            source_wp.host,
            source_wp.port
        );
    };

    let entry = dts_api::get_sync_status(dts_master_addr, task_meta).await?;
    let detail = &entry.sync_status;

    // 与原生版对齐：只校验链路活着，等价于 Replica_IO_Running = Yes。
    // 追平和延迟不在这里判断 —— 那由 check_replicate_until 用 FTWRL 期间取到的
    // 固定位点轮询，按秒算的 lag 不能当判据。
    //
    // Paused + until_synced 说明上一轮对齐设的 until 位点没清，必须先 resume，
    // 否则后面的 stop/start_until 全都跑偏，所以把 until 位点一并打出来。
    if entry.stage != "Running" {
        anyhow::bail!(
            "dts task {} for target {}:{} is {}, expected Running \
             (until_synced={}, until_position={:?}, seconds_behind_master={}, error={})",
            task_meta.task_name,
            target_wp.host,
            target_wp.port,
            entry.stage,
            detail.until_synced,
            detail.until_position(),
            detail.seconds_behind_master,
            entry.error_msg.as_deref().unwrap_or("-")
        );
    }

    info!(
        "dts task {} is running for target {}:{} (master={}, syncer={}, lag={}s)",
        task_meta.task_name,
        target_wp.host,
        target_wp.port,
        detail.master_binlog,
        detail.syncer_binlog,
        detail.seconds_behind_master
    );
    Ok(())
}

#[instrument(skip_all, fields(source_host = %source_wp.host, source_port = source_wp.port, target_host = %target_wp.host, target_port = target_wp.port), ret(level = "debug"), err)]
async fn confirm_mysql_57(
    source_wp: &db::WrapPool,
    target_wp: &db::WrapPool,
) -> anyhow::Result<()> {
    let row = sqlx::raw_sql("SHOW SLAVE STATUS")
        .fetch_optional(&target_wp.pool)
        .await?;

    let row = row.ok_or_else(|| {
        anyhow::anyhow!(
            "{}:{} has no replication configured (SHOW SLAVE STATUS returned empty)",
            target_wp.host,
            target_wp.port
        )
    })?;

    let master_host: String = row.try_get("Master_Host")?;
    let master_port: u64 = row.try_get("Master_Port")?;

    if master_host != source_wp.host || master_port != source_wp.port {
        anyhow::bail!(
            "{}:{} replicates from {}:{}, not from source {}:{}",
            target_wp.host,
            target_wp.port,
            master_host,
            master_port,
            source_wp.host,
            source_wp.port
        );
    }

    let io_running: String = row.try_get("Slave_IO_Running")?;
    if !io_running.eq_ignore_ascii_case("yes") {
        anyhow::bail!(
            "{}:{} Slave_IO_Running = {}, expected Yes",
            target_wp.host,
            target_wp.port,
            io_running
        );
    }

    Ok(())
}

#[instrument(skip_all, fields(source_host = %source_wp.host, source_port = source_wp.port, target_host = %target_wp.host, target_port = target_wp.port), ret(level = "debug"), err)]
async fn confirm_mysql_80(
    source_wp: &db::WrapPool,
    target_wp: &db::WrapPool,
) -> anyhow::Result<()> {
    let row = sqlx::raw_sql("SHOW REPLICA STATUS")
        .fetch_optional(&target_wp.pool)
        .await?;

    let row = row.ok_or_else(|| {
        anyhow::anyhow!(
            "{}:{} has no replication configured (SHOW REPLICA STATUS returned empty)",
            target_wp.host,
            target_wp.port
        )
    })?;

    let source_host: String = row.try_get("Source_Host")?;
    let source_port: u64 = row.try_get("Source_Port")?;

    if source_host != source_wp.host || source_port != source_wp.port {
        anyhow::bail!(
            "{}:{} replicates from {}:{}, not from source {}:{}",
            target_wp.host,
            target_wp.port,
            source_host,
            source_port,
            source_wp.host,
            source_wp.port
        );
    }

    let io_running: String = row.try_get("Replica_IO_Running")?;
    if !io_running.eq_ignore_ascii_case("yes") {
        anyhow::bail!(
            "{}:{} Replica_IO_Running = {}, expected Yes",
            target_wp.host,
            target_wp.port,
            io_running
        );
    }

    Ok(())
}
