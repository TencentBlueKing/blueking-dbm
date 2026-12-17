use crate::db;
use anyhow::Result;
use sqlparser::ast::{CreateTable, TableConstraint};
use tracing::{debug, instrument};

/// 从 CREATE TABLE DDL 中选择最佳索引用于分 chunk。
///
/// 优先级：PRIMARY KEY 优先；PK 不可用时从 UNIQUE KEY 里挑 rank 最优的。
/// “这个索引能不能做分块”统一由 `BestIndex::from_pk` / `from_uc` 判断，
/// 返回 Err 就跳过该候选，不会因为一个不合格的索引中止整张表。
#[instrument(skip_all, fields(host = %wp.host, port = wp.port, db = db, tbl = tbl), ret(level = "debug"), err)]
pub async fn find_best_index(
    wp: &db::WrapPool,
    db: &str,
    tbl: &str,
) -> Result<Option<db::BestIndex>> {
    let ct = db::parse_create_table(&wp.pool, db, tbl).await?;
    select_best_index(&ct)
}

/// 纯函数：从已解析的 CREATE TABLE 挑索引。
///
/// 不再维护候选列表：遍历时直接让 `from_pk` / `from_uc` 判定合格性，
/// 合格的 UK 立刻参与比较，避免“先收集再排序再构造”里排序和判定不一致。
#[instrument(skip_all, fields(tbl = ct.name.to_string()), ret(level = "debug"), err)]
fn select_best_index(ct: &CreateTable) -> Result<Option<db::BestIndex>> {
    let mut best_uk: Option<(UkRank, db::BestIndex)> = None;

    for cons in &ct.constraints {
        match cons {
            TableConstraint::PrimaryKey(pk) => match db::BestIndex::from_pk(ct, pk) {
                Ok(bi) => return Ok(Some(bi)),
                Err(e) => debug!("PK cannot be used for chunking, trying UK: {e}"),
            },
            TableConstraint::Unique(uc) => match db::BestIndex::from_uc(ct, uc) {
                Ok(bi) => {
                    let rank = uk_rank(&bi);
                    let better = match &best_uk {
                        Some((best, _)) => rank < *best,
                        None => true,
                    };
                    if better {
                        best_uk = Some((rank, bi));
                    }
                }
                Err(e) => debug!("UK cannot be used for chunking, skipping: {e}"),
            },
            _ => {}
        }
    }

    Ok(best_uk.map(|(_, bi)| bi))
}

/// UK 优先级：先避开 filesort，再比列数，最后才比正向/反向扫描。
///
/// 可空列不参与排序——`from_uc` 已经拒绝所有含可空列的索引。
/// 元组的 `Ord` 是字典序，`rank < *best` 即“严格更优”，相等时保留先出现的。
type UkRank = (u8, usize, u8);

fn uk_rank(bi: &db::BestIndex) -> UkRank {
    let (filesort, reverse) = db::direction_cost(&bi.descs);
    (filesort, bi.columns.len(), reverse)
}

#[cfg(test)]
mod tests {
    use super::*;
    use sqlparser::ast::Statement;
    use sqlparser::dialect::MySqlDialect;
    use sqlparser::parser::Parser;

    fn parse_ct(ddl: &str) -> CreateTable {
        let ast = Parser::parse_sql(&MySqlDialect {}, ddl).unwrap();
        match ast.into_iter().next().unwrap() {
            Statement::CreateTable(ct) => ct,
            _ => panic!("not a CREATE TABLE"),
        }
    }

    // ── select_best_index（完整决策链）──────────────────────────

    #[test]
    fn pk_supported_type_wins() {
        let ct = parse_ct(
            "CREATE TABLE t (
                id INT NOT NULL,
                other INT NOT NULL,
                PRIMARY KEY (id),
                UNIQUE KEY uk_other (other)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "PRIMARY");
        assert_eq!(r.columns[0].name, "id");
    }

    #[test]
    fn pk_unsupported_type_falls_back_to_uk() {
        let ct = parse_ct(
            "CREATE TABLE t (
                y YEAR NOT NULL,
                id INT NOT NULL,
                PRIMARY KEY (y),
                UNIQUE KEY uk_id (id)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_id");
    }

    #[test]
    fn pk_unsupported_and_no_uk_returns_none() {
        let ct = parse_ct("CREATE TABLE t (y YEAR NOT NULL, PRIMARY KEY (y))");
        assert!(select_best_index(&ct).unwrap().is_none());
    }

    // ── UK 优先级：filesort > 列数 > 扫描方向 ──────────────────

    fn pick_uk(ddl: &str) -> db::BestIndex {
        select_best_index(&parse_ct(ddl)).unwrap().unwrap()
    }

    fn first_unique(ct: &CreateTable) -> &sqlparser::ast::UniqueConstraint {
        ct.constraints
            .iter()
            .find_map(|c| match c {
                TableConstraint::Unique(uc) => Some(uc),
                _ => None,
            })
            .unwrap()
    }

    // ── 准入规则：from_uc 与 from_pk 必须一致 ──────────────────

    #[test]
    fn from_uc_rejects_enum_column() {
        let ct = parse_ct("CREATE TABLE t (a ENUM('x','y') NOT NULL, UNIQUE KEY uk (a))");
        let err = db::BestIndex::from_uc(&ct, first_unique(&ct))
            .unwrap_err()
            .to_string();
        assert!(err.contains("`a`"), "错误信息必须指出是哪一列: {err}");
    }

    #[test]
    fn from_uc_rejects_nullable_column() {
        let ct = parse_ct("CREATE TABLE t (a INT NULL, UNIQUE KEY uk (a))");
        let err = db::BestIndex::from_uc(&ct, first_unique(&ct))
            .unwrap_err()
            .to_string();
        assert!(err.contains("`a`"), "{err}");
        assert!(err.contains("nullable=true"), "{err}");
    }

    #[test]
    fn from_uc_rejects_unsupported_type() {
        let ct = parse_ct("CREATE TABLE t (a YEAR NOT NULL, UNIQUE KEY uk (a))");
        let err = db::BestIndex::from_uc(&ct, first_unique(&ct))
            .unwrap_err()
            .to_string();
        assert!(err.contains("`a`"), "{err}");
    }

    #[test]
    fn from_pk_also_rejects_unsupported_type() {
        let ct = parse_ct("CREATE TABLE t (a YEAR NOT NULL, PRIMARY KEY (a))");
        let pk = ct
            .constraints
            .iter()
            .find_map(|c| match c {
                TableConstraint::PrimaryKey(pk) => Some(pk),
                _ => None,
            })
            .unwrap();
        let err = db::BestIndex::from_pk(&ct, pk).unwrap_err().to_string();
        assert!(err.contains("`a`"), "{err}");
    }

    #[test]
    fn prefers_non_filesort_uk_even_with_more_columns() {
        // 3 列全 ASC 不 filesort；2 列混合必须 filesort。
        // filesort 是数量级差异，所以即便列更多也选前者。
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL, c INT NOT NULL,
                UNIQUE KEY uk_mixed (a ASC, b DESC),
                UNIQUE KEY uk_asc3 (a ASC, b ASC, c ASC)
            )",
        );
        assert_eq!(r.name, "uk_asc3");
    }

    #[test]
    fn prefers_fewer_columns_when_both_avoid_filesort() {
        // 2 列全 DESC 与 3 列全 ASC 都不 filesort，
        // 列数少意味着 boundary 更短，优先它，哪怕是反向扫描。
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL, c INT NOT NULL,
                UNIQUE KEY uk_desc2 (a DESC, b DESC),
                UNIQUE KEY uk_asc3 (a ASC, b ASC, c ASC)
            )",
        );
        assert_eq!(r.name, "uk_desc2");
    }

    #[test]
    fn prefers_all_desc_over_mixed() {
        // 同列数时，全 DESC 靠反向扫描可免 filesort，混合方向不能
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL,
                UNIQUE KEY uk_mixed (a ASC, b DESC),
                UNIQUE KEY uk_desc (a DESC, b DESC)
            )",
        );
        assert_eq!(r.name, "uk_desc");
    }

    #[test]
    fn prefers_forward_scan_when_everything_else_ties() {
        // 同列数、都不 filesort → 全 ASC 正扫优于全 DESC 反扫
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL,
                UNIQUE KEY uk_desc (a DESC, b DESC),
                UNIQUE KEY uk_asc (a ASC, b ASC)
            )",
        );
        assert_eq!(r.name, "uk_asc");
    }

    #[test]
    fn identical_keys_keep_ddl_order() {
        // 四项全等时 sort_by 是稳定排序，取 DDL 里先出现的
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL,
                UNIQUE KEY uk_first (a ASC, b ASC),
                UNIQUE KEY uk_second (a ASC, b ASC)
            )",
        );
        assert_eq!(r.name, "uk_first");
    }

    #[test]
    fn single_desc_key_is_not_filesort() {
        // 单列 DESC 属于"全 DESC"，反扫即可，不算 filesort
        let r = pick_uk(
            "CREATE TABLE t (
                a INT NOT NULL, b INT NOT NULL,
                UNIQUE KEY uk_mixed (a ASC, b DESC),
                UNIQUE KEY uk_desc1 (a DESC)
            )",
        );
        assert_eq!(r.name, "uk_desc1");
    }

    #[test]
    fn uk_with_unsupported_type_is_skipped() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a TEXT NOT NULL,
                b INT NOT NULL,
                UNIQUE KEY uk_a (a),
                UNIQUE KEY uk_b (b)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_b");
    }

    #[test]
    fn from_pk_rejects_unsupported_type() {
        let ct = parse_ct("CREATE TABLE t (y YEAR NOT NULL, PRIMARY KEY (y))");
        let pk = ct
            .constraints
            .iter()
            .find_map(|c| match c {
                TableConstraint::PrimaryKey(pk) => Some(pk),
                _ => None,
            })
            .expect("no pk constraint");
        assert!(db::BestIndex::from_pk(&ct, pk).is_err());
    }

    #[test]
    fn from_pk_keeps_desc_direction() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT NOT NULL,
                b VARCHAR(10) NOT NULL,
                PRIMARY KEY (a, b DESC)
            )",
        );
        let pk = ct
            .constraints
            .iter()
            .find_map(|c| match c {
                TableConstraint::PrimaryKey(pk) => Some(pk),
                _ => None,
            })
            .expect("no pk constraint");
        let bi = db::BestIndex::from_pk(&ct, pk).unwrap();
        assert_eq!(bi.descs, vec![false, true]);
        assert_eq!(bi.order_by_str(", "), "`a`, `b` DESC");
    }

    // ── find_best_unique_key（UK 排序）──────────────────────────

    #[test]
    fn nullable_uk_excluded_non_nullable_uk_selected() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT NOT NULL,
                b INT,
                UNIQUE KEY uk_a (a),
                UNIQUE KEY uk_b (b)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_a");
        assert!(!r.columns[0].nullable);
    }

    #[test]
    fn best_uk_prefers_fewer_columns() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT NOT NULL,
                b INT NOT NULL,
                c INT NOT NULL,
                UNIQUE KEY uk_ab (a, b),
                UNIQUE KEY uk_c (c)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_c");
    }

    #[test]
    fn nullable_uk_excluded_multi_col_non_nullable_uk_selected() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT,
                b INT NOT NULL,
                c INT NOT NULL,
                UNIQUE KEY uk_a (a),
                UNIQUE KEY uk_bc (b, c)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_bc");
    }

    #[test]
    fn nullable_only_uk_returns_none() {
        let ct = parse_ct(
            "CREATE TABLE t (
                k INT,
                UNIQUE KEY uk_k (k)
            )",
        );
        assert!(select_best_index(&ct).unwrap().is_none());
    }

    #[test]
    fn all_uks_nullable_returns_none() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT,
                b INT,
                UNIQUE KEY uk_a (a),
                UNIQUE KEY uk_b (b)
            )",
        );
        assert!(select_best_index(&ct).unwrap().is_none());
    }

    #[test]
    fn multi_col_uk_with_one_nullable_excluded() {
        let ct = parse_ct(
            "CREATE TABLE t (
                a INT,
                b INT NOT NULL,
                c INT NOT NULL,
                UNIQUE KEY uk_ab (a, b),
                UNIQUE KEY uk_c (c)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_c");
    }

    // ── enum UK 排除 ──────────────────────────────────────────

    #[test]
    fn enum_only_uk_returns_none() {
        let ct = parse_ct(
            "CREATE TABLE t (
                e ENUM('a','b','c') NOT NULL,
                id INT NOT NULL,
                UNIQUE KEY uk_e_id (e, id)
            )",
        );
        assert!(select_best_index(&ct).unwrap().is_none());
    }

    #[test]
    fn enum_uk_skipped_falls_back_to_non_enum_uk() {
        let ct = parse_ct(
            "CREATE TABLE t (
                e ENUM('a','b','c') NOT NULL,
                id INT NOT NULL,
                val INT NOT NULL,
                UNIQUE KEY uk_e_id (e, id),
                UNIQUE KEY uk_val (val)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_val");
    }

    #[test]
    fn enum_in_non_first_position_also_skipped() {
        let ct = parse_ct(
            "CREATE TABLE t (
                id INT NOT NULL,
                e ENUM('x','y') NOT NULL,
                UNIQUE KEY uk_id_e (id, e)
            )",
        );
        assert!(select_best_index(&ct).unwrap().is_none());
    }

    #[test]
    fn pk_with_enum_falls_back_to_non_enum_uk() {
        let ct = parse_ct(
            "CREATE TABLE t (
                e ENUM('a','b') NOT NULL,
                id INT NOT NULL,
                val INT NOT NULL,
                PRIMARY KEY (e, id),
                UNIQUE KEY uk_val (val)
            )",
        );
        let r = select_best_index(&ct).unwrap().unwrap();
        assert_eq!(r.name, "uk_val");
    }

    #[test]
    fn pk_with_enum_and_no_other_uk_returns_none() {
        let ct = parse_ct(
            "CREATE TABLE t (
                e ENUM('a','b') NOT NULL,
                id INT NOT NULL,
                PRIMARY KEY (e, id)
            )",
        );
        assert!(select_best_index(&ct).unwrap().is_none());
    }
}
