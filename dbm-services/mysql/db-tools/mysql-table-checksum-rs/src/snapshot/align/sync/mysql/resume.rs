//! 恢复原生复制，并确认 SQL / IO 线程确实在跑。

use crate::config;
use crate::db;
use anyhow::Result;
use sqlx::Row;
use std::time::Duration;
use tracing::{info, instrument, warn};

/// 拉起复制后的确认次数与间隔。
///
/// `START REPLICA` 返回成功**不代表**线程已经在跑：MySQL 文档明确说明该语句不验证
/// 接收线程是否连上、也不监控后续是否再次停止；8.0.26 之前遇到 MTS gap 时更是只回
/// 一个 warning、applier 并不会真正启动。因此必须回读状态确认。
const RESTORE_ATTEMPTS: u32 = 3;
const RESTORE_INTERVAL: Duration = Duration::from_millis(500);

/// `STOP` 之后等线程停稳的轮询间隔（超时用 `stop_slave_wait_timeout`）。
const STOP_POLL_INTERVAL: Duration = Duration::from_millis(100);

struct ReplicaState {
    sql_running: String,
    io_running: String,
    last_sql_errno: u32,
    last_sql_error: String,
    until_condition: String,
}

impl ReplicaState {
    /// 线程在跑**且**没有残留的 until 条件，才算恢复成功。
    ///
    /// 只看 SQL/IO 会漏掉最危险的一种状态：`START ... UNTIL` 已经发出、线程还在追位点。
    /// 此时再发 `START` 对运行中的线程是空操作（只回一个 warning），until 条件不会被
    /// 清掉；等它追上目标位点，SQL 线程会按 until 自己停下，而调用方早已返回成功，
    /// 没有谁会再来拉起 —— 复制就此永久停摆。
    fn healthy(&self) -> bool {
        self.sql_running.eq_ignore_ascii_case("yes")
            && self.io_running.eq_ignore_ascii_case("yes")
            && !self.has_pending_until()
    }

    /// 是否还挂着待追的 until 位点。
    ///
    /// 正常值是 `None`；部分版本 / 中间件读不到该列时给空串，同样按「没有」处理。
    fn has_pending_until(&self) -> bool {
        let until = self.until_condition.trim();
        !until.is_empty() && !until.eq_ignore_ascii_case("none")
    }
}

/// 恢复复制，确认 SQL / IO 线程在跑，且没有残留的 until 条件。
///
/// ## 为什么必须先清 until
///
/// 对齐流程是「`STOP` → `START ... UNTIL` → 轮询到位 → `START`」。只要中间任何一步
/// 失败（等位点超时、FTWRL 超时、下游出错、重试次数用尽），控制权落回这里时，那个
/// until 条件仍然挂在从库上，而复制线程**往往还在追位点**。
///
/// 此时直接 `START` 是空操作：MySQL 对运行中的线程只回一个 warning，不重启线程、
/// 也不清 until。于是出现最坏情况 —— 本函数回读 SQL / IO 都是 `Yes`，判定「已恢复」
/// 后返回成功，程序退出；等从库自己追上目标位点，SQL 线程按 until 条件停下，
/// 再没有任何人会来拉起它，复制就此永久停摆（延迟持续累积，且表面看不出异常）。
///
/// 因此这里先 `STOP` 让线程真正停下（until 语义随 SQL 线程停止而失效），确认两个
/// 线程都变成 `No`，再 `START`（不带 `UNTIL`）做一次干净的恢复。
///
/// ## 失败处理
///
/// 失败时返回最后一次观测到的状态（含 `Last_SQL_Errno` / `Last_SQL_Error`），
/// 调用方负责记录日志并决定是否覆盖原始的 align 错误 —— 复制停着比对齐失败严重得多。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(in crate::snapshot::align) async fn resume(wc: &db::WrapConn) -> Result<()> {
    // 先清掉上一轮 `START ... UNTIL` 留下的 until 条件：线程还在跑的时候
    // 直接 `START` 是空操作，until 不会被清，追上目标位点后 SQL 线程会自己停下。
    clear_until(wc).await?;

    let mut last: Option<anyhow::Error> = None;
    // REPLICA 语法是 8.0.22 才引入的，5.7（以及更早的 8.0）必须用 SLAVE
    let start_sql = match wc.dialect {
        db::Dialect::MySQL80 => "START REPLICA",
        db::Dialect::MySQL57 => "START SLAVE",
    };

    for attempt in 1..=RESTORE_ATTEMPTS {
        // 首次立刻确认，失败后再退避重发，成功路径不额外引入延迟
        if attempt > 1 {
            tokio::time::sleep(RESTORE_INTERVAL).await;
        }

        // 必须走 pool（另一条连接）：START REPLICA 属于隐式提交语句，走 wc.conn 会把
        // 一致性快照事务提交掉，后续 checksum 查询就读不到快照数据，产生假阳性差异。
        if let Err(e) = sqlx::raw_sql(start_sql).execute(&wc.pool).await {
            let err = anyhow::Error::from(e).context("START REPLICA failed");
            warn!(
                "restore replication on {}:{} attempt {attempt}/{RESTORE_ATTEMPTS} failed: {err:#}",
                wc.host, wc.port
            );
            last = Some(err);
            continue;
        }

        match replica_state(wc).await {
            Ok(state) if state.healthy() => {
                if attempt > 1 {
                    warn!(
                        "replication on {}:{} recovered after {attempt} attempts",
                        wc.host, wc.port
                    );
                }
                return Ok(());
            }
            Ok(state) => {
                warn!(
                    "replication on {}:{} still stopped after START REPLICA (attempt {attempt}/{RESTORE_ATTEMPTS}): \
                     SQL={} IO={} Last_SQL_Errno={} Last_SQL_Error={} Until_Condition={}",
                    wc.host,
                    wc.port,
                    state.sql_running,
                    state.io_running,
                    state.last_sql_errno,
                    state.last_sql_error,
                    state.until_condition
                );
                last = Some(anyhow::anyhow!(
                    "replica threads stopped: SQL={} IO={} Last_SQL_Errno={} Last_SQL_Error={} Until_Condition={}",
                    state.sql_running,
                    state.io_running,
                    state.last_sql_errno,
                    state.last_sql_error,
                    state.until_condition
                ));
            }
            Err(e) => {
                warn!(
                    "cannot read replication state on {}:{}: {e:#}",
                    wc.host, wc.port
                );
                last = Some(e);
            }
        }
    }

    Err(last.unwrap_or_else(|| {
        anyhow::anyhow!(
            "failed to restore replication on {}:{} after {RESTORE_ATTEMPTS} attempts",
            wc.host,
            wc.port
        )
    }))
}

async fn replica_state(wc: &db::WrapConn) -> Result<ReplicaState> {
    let (sql, sql_col, io_col) = match wc.dialect {
        db::Dialect::MySQL80 => (
            "SHOW REPLICA STATUS",
            "Replica_SQL_Running",
            "Replica_IO_Running",
        ),
        db::Dialect::MySQL57 => ("SHOW SLAVE STATUS", "Slave_SQL_Running", "Slave_IO_Running"),
    };

    let row = sqlx::raw_sql(sql)
        .fetch_optional(&wc.pool)
        .await?
        .ok_or_else(|| anyhow::anyhow!("no replication configured on {}:{}", wc.host, wc.port))?;

    // 恢复路径本身不应该因为某个字段的类型/空值细节而失败，可选字段一律兜底
    Ok(ReplicaState {
        sql_running: row.try_get(sql_col)?,
        io_running: row.try_get(io_col)?,
        last_sql_errno: row.try_get("Last_SQL_Errno").unwrap_or(0),
        last_sql_error: row.try_get("Last_SQL_Error").unwrap_or_default(),
        until_condition: row
            .try_get::<Option<String>, _>("Until_Condition")
            .ok()
            .flatten()
            .unwrap_or_default(),
    })
}

/// 清掉残留的 until 条件，让后续 `START` 从当前位点一直往下追。
///
/// 线程在跑时 `START` 是空操作，只能先用 `STOP` 让它真正停下（until 语义随 SQL
/// 线程停止而失效），再 `START`（不带 `UNTIL`）才是干净的恢复。
async fn clear_until(wc: &db::WrapConn) -> Result<()> {
    let state = replica_state(wc).await?;
    if !state.has_pending_until() {
        return Ok(());
    }

    let stop_sql = match wc.dialect {
        db::Dialect::MySQL80 => "STOP REPLICA",
        db::Dialect::MySQL57 => "STOP SLAVE",
    };
    info!(
        "replication on {}:{} still carries until condition {:?}, stopping it before start",
        wc.host, wc.port, state.until_condition
    );
    sqlx::raw_sql(stop_sql).execute(&wc.pool).await?;

    // `STOP` 返回时线程未必已经停稳，立刻 `START` 可能被当成 already running 忽略
    wait_stopped(wc, stop_sql).await
}

/// 轮询到 SQL / IO 线程都停下，超时用 `stop_slave_wait_timeout`。
async fn wait_stopped(wc: &db::WrapConn, stop_sql: &str) -> Result<()> {
    let timeout = config::CHECKSUM_CONFIG()
        .align_snapshot
        .stop_slave_wait_timeout;
    let start_at = tokio::time::Instant::now();

    loop {
        let state = replica_state(wc).await?;
        if state.sql_running.eq_ignore_ascii_case("no")
            && state.io_running.eq_ignore_ascii_case("no")
        {
            return Ok(());
        }

        if start_at.elapsed() > timeout {
            anyhow::bail!(
                "replication on {}:{} did not stop within {timeout:?} after `{stop_sql}` \
                 (SQL={}, IO={})",
                wc.host,
                wc.port,
                state.sql_running,
                state.io_running
            );
        }

        tokio::time::sleep(STOP_POLL_INTERVAL).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state(sql: &str, io: &str, until: &str) -> ReplicaState {
        ReplicaState {
            sql_running: sql.to_string(),
            io_running: io.to_string(),
            last_sql_errno: 0,
            last_sql_error: String::new(),
            until_condition: until.to_string(),
        }
    }

    #[test]
    fn running_without_until_is_healthy() {
        assert!(state("Yes", "Yes", "None").healthy());
    }

    #[test]
    fn running_with_pending_until_is_not_healthy() {
        // `START ... UNTIL` 发出后线程仍在追位点：此时再发 `START` 是空操作，
        // until 不会被清，追上目标位点后 SQL 线程会自己停下
        assert!(!state("Yes", "Yes", "Master").healthy());
        assert!(!state("Yes", "Yes", "Relay").healthy());
    }

    #[test]
    fn stopped_threads_are_not_healthy() {
        assert!(!state("No", "Yes", "None").healthy());
        assert!(!state("Yes", "No", "None").healthy());
        assert!(!state("No", "No", "None").healthy());
    }

    #[test]
    fn running_thread_flags_are_case_insensitive() {
        assert!(state("yes", "yes", "none").healthy());
        assert!(!state("yes", "yes", "master").healthy());
    }

    #[test]
    fn empty_until_condition_counts_as_none() {
        // 部分版本 / 中间件读不到 Until_Condition 时给空串，不能当成待追位点
        assert!(state("Yes", "Yes", "").healthy());
        assert!(state("Yes", "Yes", "  ").healthy());
    }
}
