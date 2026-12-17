use crate::db;
use anyhow::Result;
use sqlx::mysql::MySqlRow;
use sqlx::{AssertSqlSafe, Row};
use tracing::{debug, error, info, instrument};

#[instrument(skip_all, fields(host = %wp.host, port = wp.port, db = db, tbl = tbl), ret(level = "trace"), err)]
pub async fn fetch_table_status(
    wp: &db::WrapPool,
    db: &str,
    tbl: &str,
) -> Result<Option<MySqlRow>> {
    let escaped = tbl
        .replace('\\', "\\\\")
        .replace('%', "\\%")
        .replace('_', "\\_");
    let Some(row) = sqlx::query(AssertSqlSafe(format!(
        "SHOW TABLE STATUS FROM `{db}` LIKE '{escaped}'"
    )))
    .fetch_optional(&wp.pool)
    .await
    .inspect(|_| debug!("show table status from `{db}` like '{escaped}' success"))
    .inspect_err(|e| error!("show table status from `{db}` like '{escaped}' failed: {e}"))?
    else {
        return Ok(None);
    };

    let name: String = row.get("Name");
    if !name.eq_ignore_ascii_case(tbl) {
        // LIKE 大小写不敏感可能匹配到同库下仅大小写不同的表（lower_case_table_names=0），
        // 与 pt check_table 行为一致：跳过而非中止。
        info!("`{db}`.`{tbl}`: SHOW TABLE STATUS matched `{name}` instead, skip");
        return Ok(None);
    }
    Ok(Some(row))
}

pub fn calculate_chunk_rows(avg_row_len: i64, chunk_size: i64) -> i64 {
    chunk_size / (avg_row_len + 1) + 1
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunk_rows_typical() {
        // 1MB chunk, 200 bytes avg row → 1048576/201 + 1 = 5217
        assert_eq!(calculate_chunk_rows(200, 1048576), 5217);
    }

    #[test]
    fn chunk_rows_zero_avg_row_len() {
        // avg_row_len=0 → chunk_size/1 + 1
        assert_eq!(calculate_chunk_rows(0, 1000), 1001);
    }

    #[test]
    fn chunk_rows_large_row() {
        // avg_row_len > chunk_size → 0 + 1 = 1
        assert_eq!(calculate_chunk_rows(2000, 1000), 1);
    }

    #[test]
    fn chunk_rows_equal() {
        // avg_row_len == chunk_size → chunk_size/(chunk_size+1) + 1 = 0 + 1 = 1
        assert_eq!(calculate_chunk_rows(1000, 1000), 1);
    }
}
