//! 原生复制后端：直接用 SQL 控制与观测 target 的复制线程。
//!
//! - 本文件：启停类语句（`STOP` / `START ... UNTIL`）
//! - `wait`：轮询到位
//! - `resume`：恢复复制并确认线程在跑
//!
//! 版本差异只出现在语句与列名上，判定逻辑两个版本共用。

mod resume;
mod wait;

pub(super) use resume::resume;
pub(super) use wait::wait_caught_up;

use crate::db;
use anyhow::Result;
use sqlx::AssertSqlSafe;
use tracing::{info, instrument};

/// 停复制，等复制线程真正停住由后续的 `START ... UNTIL` 保证。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn pause(wc: &mut db::WrapConn) -> Result<()> {
    let sql = match wc.dialect {
        db::Dialect::MySQL57 => "STOP SLAVE",
        db::Dialect::MySQL80 => "STOP REPLICA",
    };
    info!("stop replication: {sql}");
    sqlx::raw_sql(sql).execute(&mut *wc.conn).await?;
    Ok(())
}

/// 让复制追到指定位点后自行停止。
///
/// 这里设下的 until 条件**只由** [`super::resume`] 负责清理：无论对齐成功还是中途
/// 失败，控制流最终都会经过 resume，由它先 `STOP` 再 `START` 把 until 清掉。
/// 新增的失败分支若绕开 resume 直接返回，就会把从库留在「一追上就自停」的状态。
#[instrument(skip_all, fields(host = %wc.host, port = wc.port), ret(level = "debug"), err)]
pub(super) async fn catch_up_to(wc: &mut db::WrapConn, log_file: &str, log_pos: u64) -> Result<()> {
    let sql = match wc.dialect {
        db::Dialect::MySQL57 => {
            format!("START SLAVE UNTIL MASTER_LOG_FILE = '{log_file}', MASTER_LOG_POS = {log_pos}")
        }
        db::Dialect::MySQL80 => format!(
            "START REPLICA UNTIL SOURCE_LOG_FILE = '{log_file}', SOURCE_LOG_POS = {log_pos}"
        ),
    };
    info!("catch up to {log_file}:{log_pos}: {sql}");
    sqlx::raw_sql(AssertSqlSafe(sql))
        .execute(&mut *wc.conn)
        .await?;
    Ok(())
}
