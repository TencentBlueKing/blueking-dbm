use crate::config::model::TableMapEntry;
use anyhow::{Result, bail};
use std::collections::{HashMap, HashSet};

#[derive(Debug)]
pub struct TableMap {
    exact: HashMap<(String, String), (String, String)>,
    wildcard: HashMap<String, String>,
}

impl TableMap {
    pub fn empty() -> Self {
        Self {
            exact: HashMap::new(),
            wildcard: HashMap::new(),
        }
    }

    pub fn is_active(&self) -> bool {
        !self.exact.is_empty() || !self.wildcard.is_empty()
    }

    pub fn new(entries: &[TableMapEntry]) -> Result<Self> {
        let mut exact: HashMap<(String, String), (String, String)> = HashMap::new();
        let mut wildcard: HashMap<String, String> = HashMap::new();

        let mut source_wildcard_dbs: HashSet<String> = HashSet::new();
        let mut target_wildcard_dbs: HashSet<String> = HashSet::new();
        let mut target_exact: HashSet<(String, String)> = HashSet::new();

        for entry in entries {
            let (src_db, src_tbl) = parse_db_tbl(&entry.source)?;
            let (tgt_db, tgt_tbl) = parse_db_tbl(&entry.target)?;

            let src_is_wildcard = src_tbl == "*";
            let tgt_is_wildcard = tgt_tbl == "*";

            if src_is_wildcard != tgt_is_wildcard {
                bail!(
                    "wildcard mismatch: {} → {}, both sides must use * or neither",
                    entry.source,
                    entry.target
                );
            }

            if src_is_wildcard {
                // source 侧: db.* 不能和同 db 下的精确表名共存
                if exact.keys().any(|(db, _)| db == &src_db) {
                    bail!(
                        "conflict: {}.* conflicts with explicit table under same db",
                        src_db
                    );
                }
                // source 侧: 同一个 db 不能出现两次 *
                if !source_wildcard_dbs.insert(src_db.clone()) {
                    bail!("duplicate source wildcard: {}.*", src_db);
                }

                // target 侧: 同理
                if target_exact.iter().any(|(db, _)| db == &tgt_db) {
                    bail!(
                        "conflict: {}.* conflicts with explicit target table under same db",
                        tgt_db
                    );
                }
                if !target_wildcard_dbs.insert(tgt_db.clone()) {
                    bail!("duplicate target wildcard: {}.*", tgt_db);
                }

                wildcard.insert(src_db, tgt_db);
            } else {
                // source 侧: 精确表不能和同 db 的 wildcard 共存
                if source_wildcard_dbs.contains(&src_db) {
                    bail!(
                        "conflict: {}.{} conflicts with {}.*",
                        src_db,
                        src_tbl,
                        src_db
                    );
                }
                // source 侧: 唯一性
                if exact.contains_key(&(src_db.clone(), src_tbl.clone())) {
                    bail!("duplicate source: {}.{}", src_db, src_tbl);
                }

                // target 侧: 精确表不能和同 db 的 wildcard 共存
                if target_wildcard_dbs.contains(&tgt_db) {
                    bail!(
                        "conflict: {}.{} conflicts with {}.*",
                        tgt_db,
                        tgt_tbl,
                        tgt_db
                    );
                }
                // target 侧: 唯一性
                if !target_exact.insert((tgt_db.clone(), tgt_tbl.clone())) {
                    bail!("duplicate target: {}.{}", tgt_db, tgt_tbl);
                }

                exact.insert((src_db, src_tbl), (tgt_db, tgt_tbl));
            }
        }

        Ok(Self { exact, wildcard })
    }

    pub fn contains_db(&self, db: &str) -> bool {
        let db = db.to_lowercase();
        self.wildcard.contains_key(&db) || self.exact.keys().any(|(d, _)| d == &db)
    }

    pub fn resolve(&self, db: &str, tbl: &str) -> Option<(String, String)> {
        let db = db.to_lowercase();
        let tbl = tbl.to_lowercase();
        if let Some((tgt_db, tgt_tbl)) = self.exact.get(&(db.clone(), tbl.clone())) {
            return Some((tgt_db.clone(), tgt_tbl.clone()));
        }
        if let Some(tgt_db) = self.wildcard.get(&db) {
            return Some((tgt_db.clone(), tbl));
        }
        None
    }
}

fn parse_db_tbl(value: &str) -> Result<(String, String)> {
    let Some((db, tbl)) = value.split_once('.') else {
        bail!("invalid format '{}', expected 'db.tbl' or 'db.*'", value);
    };

    let db = db.trim().to_lowercase();
    let tbl = tbl.trim().to_lowercase();

    if db.is_empty() {
        bail!("empty db name in '{}'", value);
    }
    if tbl.is_empty() {
        bail!("empty tbl name in '{}'", value);
    }
    if tbl != "*" && tbl.contains('*') {
        bail!(
            "invalid wildcard in '{}', only '*' is allowed as tbl name",
            value
        );
    }

    Ok((db, tbl))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::model::TableMapEntry;

    fn entry(source: &str, target: &str) -> TableMapEntry {
        TableMapEntry {
            source: source.to_string(),
            target: target.to_string(),
        }
    }

    // ── parse_db_tbl ────────────────────────────────────────────

    #[test]
    fn parse_db_tbl_valid_exact() {
        let (db, tbl) = parse_db_tbl("mydb.mytable").unwrap();
        assert_eq!(db, "mydb");
        assert_eq!(tbl, "mytable");
    }

    #[test]
    fn parse_db_tbl_valid_wildcard() {
        let (db, tbl) = parse_db_tbl("mydb.*").unwrap();
        assert_eq!(db, "mydb");
        assert_eq!(tbl, "*");
    }

    #[test]
    fn parse_db_tbl_case_lowering() {
        let (db, tbl) = parse_db_tbl("MyDB.MyTable").unwrap();
        assert_eq!(db, "mydb");
        assert_eq!(tbl, "mytable");
    }

    #[test]
    fn parse_db_tbl_trims_whitespace() {
        let (db, tbl) = parse_db_tbl("  mydb . mytable  ").unwrap();
        assert_eq!(db, "mydb");
        assert_eq!(tbl, "mytable");
    }

    #[test]
    fn parse_db_tbl_no_dot() {
        let err = parse_db_tbl("nodot").unwrap_err();
        assert!(err.to_string().contains("invalid format"));
    }

    #[test]
    fn parse_db_tbl_empty_db() {
        let err = parse_db_tbl(".tbl").unwrap_err();
        assert!(err.to_string().contains("empty db name"));
    }

    #[test]
    fn parse_db_tbl_empty_tbl() {
        let err = parse_db_tbl("db.").unwrap_err();
        assert!(err.to_string().contains("empty tbl name"));
    }

    #[test]
    fn parse_db_tbl_invalid_partial_wildcard() {
        let err = parse_db_tbl("db.t*").unwrap_err();
        assert!(err.to_string().contains("invalid wildcard"));
    }

    #[test]
    fn parse_db_tbl_invalid_partial_wildcard_prefix() {
        let err = parse_db_tbl("db.*suffix").unwrap_err();
        assert!(err.to_string().contains("invalid wildcard"));
    }

    // ── TableMap::new() happy paths ─────────────────────────────

    #[test]
    fn new_exact_only() {
        let entries = vec![entry("db1.t1", "db2.t1"), entry("db1.t2", "db2.t2")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.is_active());
        assert_eq!(tm.exact.len(), 2);
        assert!(tm.wildcard.is_empty());
    }

    #[test]
    fn new_wildcard_only() {
        let entries = vec![entry("src1.*", "tgt1.*"), entry("src2.*", "tgt2.*")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.is_active());
        assert!(tm.exact.is_empty());
        assert_eq!(tm.wildcard.len(), 2);
    }

    #[test]
    fn new_mixed_different_dbs() {
        let entries = vec![entry("db1.*", "db2.*"), entry("db3.t1", "db4.t1")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(tm.wildcard.len(), 1);
        assert_eq!(tm.exact.len(), 1);
    }

    #[test]
    fn new_empty_entries() {
        let tm = TableMap::new(&[]).unwrap();
        assert!(!tm.is_active());
    }

    // ── TableMap::new() conflict detection ──────────────────────

    #[test]
    fn new_err_wildcard_mismatch_src_wild_tgt_exact() {
        let entries = vec![entry("db1.*", "db2.t1")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("wildcard mismatch"));
    }

    #[test]
    fn new_err_wildcard_mismatch_src_exact_tgt_wild() {
        let entries = vec![entry("db1.t1", "db2.*")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("wildcard mismatch"));
    }

    #[test]
    fn new_err_duplicate_source_wildcard() {
        let entries = vec![entry("db1.*", "tgt1.*"), entry("db1.*", "tgt2.*")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("duplicate source wildcard"));
    }

    #[test]
    fn new_err_duplicate_target_wildcard() {
        let entries = vec![entry("src1.*", "tgt1.*"), entry("src2.*", "tgt1.*")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("duplicate target wildcard"));
    }

    #[test]
    fn new_err_source_wildcard_conflicts_with_exact() {
        // exact first, then wildcard on same source db
        let entries = vec![entry("db1.t1", "db2.t1"), entry("db1.*", "db3.*")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("conflict"));
    }

    #[test]
    fn new_err_source_exact_conflicts_with_wildcard() {
        // wildcard first, then exact on same source db
        let entries = vec![entry("db1.*", "db2.*"), entry("db1.t1", "db3.t1")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("conflict"));
    }

    #[test]
    fn new_err_target_wildcard_conflicts_with_exact() {
        // exact target first, then wildcard target on same db
        let entries = vec![entry("src1.t1", "tgt1.t1"), entry("src2.*", "tgt1.*")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("conflict"));
    }

    #[test]
    fn new_err_target_exact_conflicts_with_wildcard() {
        // wildcard target first, then exact target on same db
        let entries = vec![entry("src1.*", "tgt1.*"), entry("src2.t1", "tgt1.t1")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("conflict"));
    }

    #[test]
    fn new_err_duplicate_source_exact() {
        let entries = vec![entry("db1.t1", "db2.t1"), entry("db1.t1", "db3.t2")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("duplicate source"));
    }

    #[test]
    fn new_err_duplicate_target_exact() {
        let entries = vec![entry("db1.t1", "db2.t1"), entry("db3.t2", "db2.t1")];
        let err = TableMap::new(&entries).unwrap_err();
        assert!(err.to_string().contains("duplicate target"));
    }

    // ── resolve() ───────────────────────────────────────────────

    #[test]
    fn resolve_exact_match() {
        let entries = vec![entry("db1.t1", "db2.t2")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(tm.resolve("db1", "t1"), Some(("db2".into(), "t2".into())));
    }

    #[test]
    fn resolve_wildcard_match() {
        let entries = vec![entry("src.*", "tgt.*")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(
            tm.resolve("src", "any_table"),
            Some(("tgt".into(), "any_table".into()))
        );
    }

    #[test]
    fn resolve_no_match() {
        let entries = vec![entry("db1.t1", "db2.t2")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(tm.resolve("db1", "unknown"), None);
        assert_eq!(tm.resolve("unknown", "t1"), None);
    }

    #[test]
    fn resolve_case_insensitive() {
        let entries = vec![entry("db1.t1", "db2.t2")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(tm.resolve("DB1", "T1"), Some(("db2".into(), "t2".into())));
    }

    #[test]
    fn resolve_wildcard_case_insensitive() {
        let entries = vec![entry("src.*", "tgt.*")];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(
            tm.resolve("SRC", "MyTable"),
            Some(("tgt".into(), "mytable".into()))
        );
    }

    #[test]
    fn resolve_exact_takes_precedence_over_nothing() {
        let entries = vec![
            entry("db1.t1", "mapped_db.mapped_t"),
            entry("db2.*", "db3.*"),
        ];
        let tm = TableMap::new(&entries).unwrap();
        assert_eq!(
            tm.resolve("db1", "t1"),
            Some(("mapped_db".into(), "mapped_t".into()))
        );
        assert_eq!(
            tm.resolve("db2", "anything"),
            Some(("db3".into(), "anything".into()))
        );
    }

    #[test]
    fn resolve_empty_table_map() {
        let tm = TableMap::empty();
        assert_eq!(tm.resolve("db", "tbl"), None);
    }

    // ── contains_db() ───────────────────────────────────────────

    #[test]
    fn contains_db_with_exact_entries() {
        let entries = vec![entry("db1.t1", "db2.t1")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.contains_db("db1"));
        assert!(!tm.contains_db("db2"));
    }

    #[test]
    fn contains_db_with_wildcard_entries() {
        let entries = vec![entry("src.*", "tgt.*")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.contains_db("src"));
        assert!(!tm.contains_db("tgt"));
    }

    #[test]
    fn contains_db_case_insensitive() {
        let entries = vec![entry("MyDb.t1", "other.t1")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.contains_db("mydb"));
        assert!(tm.contains_db("MYDB"));
        assert!(tm.contains_db("MyDb"));
    }

    #[test]
    fn contains_db_nonexistent() {
        let entries = vec![entry("db1.t1", "db2.t1")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(!tm.contains_db("nope"));
    }

    #[test]
    fn contains_db_empty_map() {
        let tm = TableMap::empty();
        assert!(!tm.contains_db("anything"));
    }

    // ── is_active() / empty() ───────────────────────────────────

    #[test]
    fn empty_is_not_active() {
        let tm = TableMap::empty();
        assert!(!tm.is_active());
    }

    #[test]
    fn with_exact_is_active() {
        let entries = vec![entry("db1.t1", "db2.t1")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.is_active());
    }

    #[test]
    fn with_wildcard_is_active() {
        let entries = vec![entry("db1.*", "db2.*")];
        let tm = TableMap::new(&entries).unwrap();
        assert!(tm.is_active());
    }
}
