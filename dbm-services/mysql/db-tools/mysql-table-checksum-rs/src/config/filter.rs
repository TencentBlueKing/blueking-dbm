use crate::config::model::FilterConfig;
use regex::Regex;
use std::collections::{HashMap, HashSet};

pub struct Filter {
    include_dbs: HashSet<String>,
    ignore_dbs: HashSet<String>,
    include_tables_all: HashSet<String>,
    include_tables_by_db: HashMap<String, HashSet<String>>,
    ignore_tables_all: HashSet<String>,
    ignore_tables_by_db: HashMap<String, HashSet<String>>,
    include_db_regex: Option<Regex>,
    ignore_db_regex: Option<Regex>,
    include_table_regex: Option<Regex>,
    ignore_table_regex: Option<Regex>,
}

impl Filter {
    pub fn new(config: &FilterConfig) -> Result<Self, regex::Error> {
        let include_dbs: HashSet<String> =
            config.databases.iter().map(|s| s.to_lowercase()).collect();
        let ignore_dbs: HashSet<String> = config
            .ignore_databases
            .iter()
            .map(|s| s.to_lowercase())
            .collect();

        let mut include_tables_all = HashSet::new();
        let mut include_tables_by_db: HashMap<String, HashSet<String>> = HashMap::new();
        parse_qualified_names(
            &config.tables,
            &mut include_tables_all,
            &mut include_tables_by_db,
        );

        let mut ignore_tables_all = HashSet::new();
        let mut ignore_tables_by_db: HashMap<String, HashSet<String>> = HashMap::new();
        parse_qualified_names(
            &config.ignore_tables,
            &mut ignore_tables_all,
            &mut ignore_tables_by_db,
        );

        let include_db_regex = config
            .databases_regex
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(Regex::new)
            .transpose()?;
        let ignore_db_regex = config
            .ignore_databases_regex
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(Regex::new)
            .transpose()?;
        let include_table_regex = config
            .tables_regex
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(Regex::new)
            .transpose()?;
        let ignore_table_regex = config
            .ignore_tables_regex
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(Regex::new)
            .transpose()?;

        Ok(Self {
            include_dbs,
            ignore_dbs,
            include_tables_all,
            include_tables_by_db,
            ignore_tables_all,
            ignore_tables_by_db,
            include_db_regex,
            ignore_db_regex,
            include_table_regex,
            ignore_table_regex,
        })
    }

    /// 与 pt-table-checksum database_is_allowed 对齐：串行关卡，每一关不过就 return false。
    ///
    /// ignore 关卡：命中即拒绝。
    /// include 关卡：每个配置项是独立关卡（AND 语义），配了但没命中就拒绝。
    pub fn db_allowed(&self, db: &str) -> bool {
        let db = db.to_lowercase();

        if self.ignore_dbs.contains(&db) {
            return false;
        }
        if let Some(re) = &self.ignore_db_regex {
            if re.is_match(&db) {
                return false;
            }
        }

        if !self.include_dbs.is_empty() && !self.include_dbs.contains(&db) {
            return false;
        }
        if let Some(re) = &self.include_db_regex {
            if !re.is_match(&db) {
                return false;
            }
        }

        true
    }

    /// 与 pt-table-checksum table_is_allowed 对齐：串行关卡。
    ///
    /// include 列表（plain + qualified）合并为一个关卡，
    /// include 正则是独立关卡（AND 语义）。
    pub fn table_allowed(&self, db: &str, tbl: &str) -> bool {
        let db = db.to_lowercase();
        let tbl = tbl.to_lowercase();

        if self.ignore_tables_all.contains(&tbl) {
            return false;
        }
        if let Some(tables) = self.ignore_tables_by_db.get(&db) {
            if tables.contains(&tbl) {
                return false;
            }
        }
        if let Some(re) = &self.ignore_table_regex {
            if re.is_match(&tbl) {
                return false;
            }
        }

        let has_table_list =
            !self.include_tables_all.is_empty() || !self.include_tables_by_db.is_empty();
        if has_table_list {
            let in_all = self.include_tables_all.contains(&tbl);
            let in_db = self
                .include_tables_by_db
                .get(&db)
                .map_or(false, |t| t.contains(&tbl));
            if !in_all && !in_db {
                return false;
            }
        }
        if let Some(re) = &self.include_table_regex {
            if !re.is_match(&tbl) {
                return false;
            }
        }

        true
    }

    pub fn is_checkable(&self, db: &str, tbl: &str) -> bool {
        self.db_allowed(db) && self.table_allowed(db, tbl)
    }
}

fn parse_qualified_names(
    items: &[String],
    all: &mut HashSet<String>,
    by_db: &mut HashMap<String, HashSet<String>>,
) {
    for item in items {
        let item = item.trim().to_lowercase();
        if item.is_empty() {
            continue;
        }
        if let Some((db, tbl)) = item.split_once('.') {
            by_db
                .entry(db.to_string())
                .or_default()
                .insert(tbl.to_string());
        } else {
            all.insert(item);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::model::FilterConfig;

    fn empty_config() -> FilterConfig {
        FilterConfig {
            databases: vec![],
            tables: vec![],
            ignore_databases: vec![],
            ignore_tables: vec![],
            databases_regex: None,
            tables_regex: None,
            ignore_databases_regex: None,
            ignore_tables_regex: None,
        }
    }

    // ── db_allowed ──────────────────────────────────────────────

    #[test]
    fn db_allowed_default_config_blocks_system_dbs() {
        let cfg = FilterConfig::default();
        let f = Filter::new(&cfg).unwrap();
        for db in &[
            // DBM 平台默认
            "mysql",
            "test",
            "db_infobase",
            "information_schema",
            "performance_schema",
            "sys",
            "infodba_schema",
            // pt 硬编码
            "lost+found",
            "percona_schema",
        ] {
            assert!(
                !f.db_allowed(db),
                "{db} should be blocked by default ignore list"
            );
        }
    }

    #[test]
    fn table_allowed_default_config_blocks_mysql_system_tables() {
        let cfg = FilterConfig::default();
        let f = Filter::new(&cfg).unwrap();
        for tbl in &[
            "general_log",
            "gtid_executed",
            "innodb_index_stats",
            "innodb_table_stats",
            "slave_master_info",
            "slave_relay_log_info",
            "slave_worker_info",
            "slow_log",
        ] {
            assert!(
                !f.table_allowed("mysql", tbl),
                "mysql.{tbl} should be blocked by default ignore list"
            );
        }
    }

    #[test]
    fn db_allowed_default_config_allows_user_dbs() {
        let cfg = FilterConfig::default();
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("myapp"));
        assert!(f.db_allowed("production"));
    }

    #[test]
    fn db_allowed_default_config_blocks_regex_matches() {
        let cfg = FilterConfig::default();
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("stage_truncate_20240101"));
        assert!(!f.db_allowed("bak_mydb"));
    }

    #[test]
    fn db_allowed_include_whitelist_mode() {
        let cfg = FilterConfig {
            databases: vec!["db_a".into(), "db_b".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("db_a"));
        assert!(f.db_allowed("db_b"));
        assert!(
            !f.db_allowed("db_c"),
            "unlisted db must be rejected in whitelist mode"
        );
    }

    #[test]
    fn db_allowed_ignore_blacklist() {
        let cfg = FilterConfig {
            ignore_databases: vec!["baddb".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("baddb"));
        assert!(f.db_allowed("gooddb"));
    }

    #[test]
    fn db_allowed_regex_include() {
        let cfg = FilterConfig {
            databases_regex: Some("^app_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("app_prod"));
        assert!(f.db_allowed("app_staging"));
        assert!(!f.db_allowed("other_db"));
    }

    #[test]
    fn db_allowed_regex_ignore() {
        let cfg = FilterConfig {
            ignore_databases_regex: Some("^tmp_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("tmp_scratch"));
        assert!(f.db_allowed("production"));
    }

    #[test]
    fn db_allowed_case_insensitive() {
        let cfg = FilterConfig {
            databases: vec!["MyApp".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("myapp"));
        assert!(f.db_allowed("MYAPP"));
        assert!(f.db_allowed("MyApp"));
    }

    #[test]
    fn db_allowed_ignore_case_insensitive() {
        let cfg = FilterConfig {
            ignore_databases: vec!["BadDB".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("baddb"));
        assert!(!f.db_allowed("BADDB"));
        assert!(!f.db_allowed("BadDB"));
    }

    #[test]
    fn db_allowed_ignore_beats_include() {
        let cfg = FilterConfig {
            databases: vec!["shared".into()],
            ignore_databases: vec!["shared".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("shared"), "ignore must win over include");
    }

    #[test]
    fn db_allowed_ignore_regex_beats_include_list() {
        let cfg = FilterConfig {
            databases: vec!["app_tmp_1".into()],
            ignore_databases_regex: Some("^app_tmp_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(
            !f.db_allowed("app_tmp_1"),
            "ignore regex must win over include list"
        );
    }

    #[test]
    fn db_allowed_empty_config_allows_everything() {
        let cfg = empty_config();
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("anything"));
        assert!(f.db_allowed("mysql"));
    }

    // ── table_allowed ───────────────────────────────────────────

    #[test]
    fn table_allowed_plain_name_include() {
        let cfg = FilterConfig {
            tables: vec!["users".into(), "orders".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("any_db", "users"));
        assert!(f.table_allowed("any_db", "orders"));
        assert!(
            !f.table_allowed("any_db", "products"),
            "unlisted table rejected"
        );
    }

    #[test]
    fn table_allowed_plain_name_ignore() {
        let cfg = FilterConfig {
            ignore_tables: vec!["tmp".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.table_allowed("any_db", "tmp"));
        assert!(f.table_allowed("any_db", "users"));
    }

    #[test]
    fn table_allowed_qualified_include() {
        let cfg = FilterConfig {
            tables: vec!["mydb.users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("mydb", "users"));
        assert!(
            !f.table_allowed("other_db", "users"),
            "qualified include scoped to db"
        );
    }

    #[test]
    fn table_allowed_qualified_ignore() {
        let cfg = FilterConfig {
            ignore_tables: vec!["mydb.debug_log".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.table_allowed("mydb", "debug_log"));
        assert!(
            f.table_allowed("other_db", "debug_log"),
            "qualified ignore scoped to db"
        );
    }

    #[test]
    fn table_allowed_mixed_plain_and_qualified_include() {
        let cfg = FilterConfig {
            tables: vec!["global_tbl".into(), "specific_db.local_tbl".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("any_db", "global_tbl"));
        assert!(f.table_allowed("specific_db", "local_tbl"));
        assert!(!f.table_allowed("other_db", "local_tbl"));
        assert!(!f.table_allowed("any_db", "unknown_tbl"));
    }

    #[test]
    fn table_allowed_regex_include() {
        let cfg = FilterConfig {
            tables_regex: Some("^tbl_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("db", "tbl_users"));
        assert!(!f.table_allowed("db", "other"));
    }

    #[test]
    fn table_allowed_regex_ignore() {
        let cfg = FilterConfig {
            ignore_tables_regex: Some("_bak$".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.table_allowed("db", "users_bak"));
        assert!(f.table_allowed("db", "users"));
    }

    #[test]
    fn table_allowed_ignore_beats_include() {
        let cfg = FilterConfig {
            tables: vec!["orders".into()],
            ignore_tables: vec!["orders".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(
            !f.table_allowed("db", "orders"),
            "ignore must win over include"
        );
    }

    #[test]
    fn table_allowed_ignore_regex_beats_include_list() {
        let cfg = FilterConfig {
            tables: vec!["log_2024".into()],
            ignore_tables_regex: Some("^log_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(
            !f.table_allowed("db", "log_2024"),
            "ignore regex must win over include list"
        );
    }

    #[test]
    fn table_allowed_case_insensitive() {
        let cfg = FilterConfig {
            tables: vec!["Users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("db", "users"));
        assert!(f.table_allowed("db", "USERS"));
        assert!(f.table_allowed("db", "Users"));
    }

    #[test]
    fn table_allowed_qualified_case_insensitive() {
        let cfg = FilterConfig {
            ignore_tables: vec!["MyDB.MyTbl".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.table_allowed("mydb", "mytbl"));
        assert!(!f.table_allowed("MYDB", "MYTBL"));
    }

    #[test]
    fn table_allowed_empty_config_allows_everything() {
        let cfg = empty_config();
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("db", "any_table"));
    }

    // ── is_checkable ────────────────────────────────────────────

    #[test]
    fn is_checkable_both_pass() {
        let cfg = FilterConfig {
            databases: vec!["prod".into()],
            tables: vec!["users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.is_checkable("prod", "users"));
    }

    #[test]
    fn is_checkable_db_rejected() {
        let cfg = FilterConfig {
            databases: vec!["prod".into()],
            tables: vec!["users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.is_checkable("staging", "users"));
    }

    #[test]
    fn is_checkable_table_rejected() {
        let cfg = FilterConfig {
            databases: vec!["prod".into()],
            tables: vec!["users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.is_checkable("prod", "debug_log"));
    }

    #[test]
    fn is_checkable_both_rejected() {
        let cfg = FilterConfig {
            databases: vec!["prod".into()],
            tables: vec!["users".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.is_checkable("staging", "debug_log"));
    }

    #[test]
    fn is_checkable_combined_ignore_and_include() {
        let cfg = FilterConfig {
            databases: vec!["app".into()],
            ignore_tables: vec!["app.secrets".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.is_checkable("app", "users"));
        assert!(!f.is_checkable("app", "secrets"));
        assert!(!f.is_checkable("other", "users"));
    }

    // ── Edge cases ──────────────────────────────────────────────

    #[test]
    fn new_invalid_db_regex_returns_error() {
        let cfg = FilterConfig {
            databases_regex: Some("[invalid".into()),
            ..empty_config()
        };
        assert!(Filter::new(&cfg).is_err());
    }

    #[test]
    fn new_invalid_ignore_db_regex_returns_error() {
        let cfg = FilterConfig {
            ignore_databases_regex: Some("(unclosed".into()),
            ..empty_config()
        };
        assert!(Filter::new(&cfg).is_err());
    }

    #[test]
    fn new_invalid_table_regex_returns_error() {
        let cfg = FilterConfig {
            tables_regex: Some("*bad".into()),
            ..empty_config()
        };
        assert!(Filter::new(&cfg).is_err());
    }

    #[test]
    fn new_invalid_ignore_table_regex_returns_error() {
        let cfg = FilterConfig {
            ignore_tables_regex: Some("[".into()),
            ..empty_config()
        };
        assert!(Filter::new(&cfg).is_err());
    }

    #[test]
    fn new_empty_regex_string_treated_as_none() {
        let cfg = FilterConfig {
            databases_regex: Some("".into()),
            tables_regex: Some("".into()),
            ignore_databases_regex: Some("".into()),
            ignore_tables_regex: Some("".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("anything"));
        assert!(f.table_allowed("db", "anything"));
    }

    #[test]
    fn both_include_and_ignore_set_ignore_wins() {
        let cfg = FilterConfig {
            databases: vec!["overlap_db".into()],
            ignore_databases: vec!["overlap_db".into()],
            tables: vec!["overlap_tbl".into()],
            ignore_tables: vec!["overlap_tbl".into()],
            databases_regex: None,
            tables_regex: None,
            ignore_databases_regex: None,
            ignore_tables_regex: None,
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(!f.db_allowed("overlap_db"));
        assert!(!f.table_allowed("any", "overlap_tbl"));
        assert!(!f.is_checkable("overlap_db", "overlap_tbl"));
    }

    #[test]
    fn whitespace_in_table_names_trimmed() {
        let cfg = FilterConfig {
            tables: vec!["  users  ".into()],
            ignore_tables: vec!["  logs  ".into()],
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.table_allowed("db", "users"));
        assert!(!f.table_allowed("db", "logs"));
    }

    #[test]
    fn include_db_list_and_regex_are_independent_gates() {
        // pt AND 语义：列表和正则是独立关卡，必须同时通过
        let cfg = FilterConfig {
            databases: vec!["auto_prod".into(), "manual_db".into()],
            databases_regex: Some("^auto_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(f.db_allowed("auto_prod"), "in list AND matches regex");
        assert!(!f.db_allowed("manual_db"), "in list but regex rejects");
        assert!(
            !f.db_allowed("auto_staging"),
            "matches regex but list rejects"
        );
        assert!(!f.db_allowed("random_db"), "neither");
    }

    #[test]
    fn include_table_list_and_regex_are_independent_gates() {
        // pt AND 语义
        let cfg = FilterConfig {
            tables: vec!["auto_users".into(), "manual_tbl".into()],
            tables_regex: Some("^auto_.*".into()),
            ..empty_config()
        };
        let f = Filter::new(&cfg).unwrap();
        assert!(
            f.table_allowed("db", "auto_users"),
            "in list AND matches regex"
        );
        assert!(
            !f.table_allowed("db", "manual_tbl"),
            "in list but regex rejects"
        );
        assert!(
            !f.table_allowed("db", "auto_orders"),
            "matches regex but list rejects"
        );
        assert!(!f.table_allowed("db", "random_tbl"), "neither");
    }
}
