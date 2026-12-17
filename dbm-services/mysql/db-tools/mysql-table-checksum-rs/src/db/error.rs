use sqlx::mysql::MySqlDatabaseError;

/// 取出 MySQL 服务端返回的错误号（errno）。
///
/// 沿 `anyhow` 的整条错误链查找，非数据库错误返回 `None`。
pub fn mysql_errno(e: &anyhow::Error) -> Option<u16> {
    e.chain().find_map(|cause| {
        let sqlx::Error::Database(db) = cause.downcast_ref::<sqlx::Error>()? else {
            return None;
        };
        Some(db.try_downcast_ref::<MySqlDatabaseError>()?.number())
    })
}

/// 单表级故障：这张表本轮校验不了，但其它表应该继续。
///
/// 这类错误只影响一张表，让它一路 `?` 到 `main` 的代价是把整轮进度丢掉、进度停在
/// `pending` 后 resume 反复撞同一张表；跳过并把原因落库，信息一样保留，还不会卡住别的表。
///
/// 与之相对的是**实例级故障**（连接断开、权限不足、结果表/进度表不存在、磁盘满），
/// 那些必须继续报错 —— 调用方「先写结果表」的顺序保证了这一点：
/// 结果表写不进去时，跳过流程自身就会失败上抛。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TableUnusable {
    /// 1146 `ER_NO_SUCH_TABLE`：表在数据字典里已消失（被 DROP）
    Missing,
    /// 1412 `ER_TABLE_DEF_CHANGED`：一致性快照期间表被 ALTER / TRUNCATE
    Changed,
    /// 数据字典里有、引擎层面读不了：ibd 丢失 / tablespace 未 attach / 崩溃标记
    Unreadable,
}

/// 判定错误是否属于「单表不可用」，是则返回具体类别。
///
/// | errno | 名称 | 类别 |
/// |-------|------|------|
/// | 1146 | `ER_NO_SUCH_TABLE` | `Missing` |
/// | 1412 | `ER_TABLE_DEF_CHANGED` | `Changed` |
/// | 1932 | `Table doesn't exist in engine`（ibd 丢失的典型报法） | `Unreadable` |
/// | 1812 | `ER_TABLESPACE_MISSING` | `Unreadable` |
/// | 1815 | `ER_TABLESPACE_DISCARDED` | `Unreadable` |
/// | 145  | `Table is marked as crashed and should be repaired` | `Unreadable` |
/// | 1194 | `Table is crashed and last repair failed` | `Unreadable` |
///
/// 刻意**不**包含 1030（`Got error N from storage engine`）：它既可能是单表 ibd 损坏，
/// 也可能是磁盘满 / IO 故障这类实例级问题，一律跳过会把全局故障掩盖成「几千张表都跳过」。
pub fn table_unusable(e: &anyhow::Error) -> Option<TableUnusable> {
    match mysql_errno(e)? {
        1146 => Some(TableUnusable::Missing),
        1412 => Some(TableUnusable::Changed),
        1932 | 1812 | 1815 | 145 | 1194 => Some(TableUnusable::Unreadable),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn non_database_error_is_not_unusable() {
        let e = anyhow::anyhow!("plain error");
        assert_eq!(mysql_errno(&e), None);
        assert_eq!(table_unusable(&e), None);
    }

    #[test]
    fn wrapped_non_database_error_is_not_unusable() {
        let e = anyhow::anyhow!("inner").context("outer");
        assert_eq!(mysql_errno(&e), None);
        assert_eq!(table_unusable(&e), None);
    }
}
