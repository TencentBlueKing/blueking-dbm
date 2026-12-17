use anyhow::{Context, Result, anyhow};
use regex::Regex;

#[derive(Debug, Clone)]
pub struct Version {
    pub major: u16,
    pub minor: u16,
    pub patch: u16,
}

impl Version {
    pub fn new(major: u16, minor: u16, patch: u16) -> Self {
        Version {
            major,
            minor,
            patch,
        }
    }
}

#[derive(Debug, Clone)]
pub enum Product {
    Spider(Spider),
    TdbCtl(TdbCtl),
    MySQL(MySQL),
}

#[derive(Debug, Clone)]
pub enum Spider {
    V1(Version),
    V3(Version),
    V4(Version),
}

#[derive(Debug, Clone)]
pub enum MySQL {
    TMySQL55(Version),
    TMySQL56(Version),
    TMySQL57(Version),
    TxSQL8(Version),
    Community8(Version),
}

#[derive(Debug, Clone)]
pub enum TdbCtl {
    V1(Version),
    V2(Version),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Dialect {
    MySQL57,
    MySQL80,
}

impl Product {
    pub fn new(raw_version: &str) -> Result<Self> {
        let lower = raw_version.to_lowercase();

        if lower.contains("spider") {
            let re = Regex::new(r"tspider-(\d+)\.(\d+)\.(\d+)").context("tspider")?;
            let v = Self::parse_by_regex(&re, &lower)?;
            match v.major {
                1 => Ok(Product::Spider(Spider::V1(v))),
                3 => Ok(Product::Spider(Spider::V3(v))),
                4 => Ok(Product::Spider(Spider::V4(v))),
                _ => Err(anyhow!("unsupported spider version {:?}", v)),
            }
        } else if lower.contains("tdbctl") {
            let re = Regex::new(r"tdbctl-(\d+)\.(\d+)\.(\d+)").context("tdbctl")?;
            let v = Self::parse_by_regex(&re, &lower)?;
            match v.major {
                1 => Ok(Product::TdbCtl(TdbCtl::V1(v))),
                2 => Ok(Product::TdbCtl(TdbCtl::V2(v))),
                _ => Err(anyhow!("unsupported tdbctl version {:?}", v)),
            }
        } else if lower.contains("tmysql") {
            let re = Regex::new(r"^(\d+)\.(\d+)\.(\d+)-tmysql").context("tmysql")?;
            let v = Self::parse_by_regex(&re, &lower)?;
            match (v.major, v.minor) {
                (5, 5) => Ok(Product::MySQL(MySQL::TMySQL55(v))),
                (5, 6) => Ok(Product::MySQL(MySQL::TMySQL56(v))),
                (5, 7) => Ok(Product::MySQL(MySQL::TMySQL57(v))),
                _ => anyhow::bail!("unsupported tmysql version: {:?}", v),
            }
        } else if lower.contains("txsql") {
            let re = Regex::new(r"^(\d+)\.(\d+)\.(\d+)-txsql").context("txsql")?;
            let v = Self::parse_by_regex(&re, &lower)?;
            match v.major {
                8 => Ok(Product::MySQL(MySQL::TxSQL8(v))),
                _ => anyhow::bail!("unsupported txsql version: {:?}", v),
            }
        } else {
            let re = Regex::new(r"^(\d+)\.(\d+)\.(\d+)").context("community")?;
            let v = Self::parse_by_regex(&re, &lower)?;
            match v.major {
                5 => match v.minor {
                    7 => Ok(Product::MySQL(MySQL::TMySQL57(v))),
                    _ => anyhow::bail!("unsupported community mysql version: {:?}", v),
                },
                8 => Ok(Product::MySQL(MySQL::Community8(v))),
                _ => anyhow::bail!("unsupported community mysql version: {:?}", v),
            }
        }
    }

    fn parse_by_regex(re: &Regex, raw_version: &str) -> Result<Version> {
        let c = re
            .captures(raw_version)
            .context(format!("capture version from: {raw_version}"))?;

        Ok(Version::new(c[1].parse()?, c[2].parse()?, c[3].parse()?))
    }

    pub fn dialect(&self) -> Dialect {
        match self {
            Product::MySQL(MySQL::TMySQL55(_))
            | Product::MySQL(MySQL::TMySQL56(_))
            | Product::MySQL(MySQL::TMySQL57(_)) => Dialect::MySQL57,

            Product::MySQL(MySQL::TxSQL8(_)) | Product::MySQL(MySQL::Community8(_)) => {
                Dialect::MySQL80
            }

            Product::Spider(Spider::V1(_) | Spider::V3(_)) => Dialect::MySQL57,
            Product::Spider(Spider::V4(_)) => Dialect::MySQL80,

            Product::TdbCtl(TdbCtl::V1(_)) => Dialect::MySQL57,
            Product::TdbCtl(TdbCtl::V2(_)) => Dialect::MySQL80,
        }
    }
}

impl std::fmt::Display for Dialect {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Dialect::MySQL57 => write!(f, "MySQL57"),
            Dialect::MySQL80 => write!(f, "MySQL80"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // ── Product::new() happy paths ──

    #[test]
    fn tmysql55() {
        let p = Product::new("5.5.40-tmysql-1.2.3-log").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::TMySQL55(v)) if v.major == 5 && v.minor == 5 && v.patch == 40)
        );
    }

    #[test]
    fn tmysql56() {
        let p = Product::new("5.6.30-tmysql-2.0.1-log").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::TMySQL56(v)) if v.major == 5 && v.minor == 6 && v.patch == 30)
        );
    }

    #[test]
    fn tmysql57() {
        let p = Product::new("5.7.20-tmysql-3.3.0-log").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::TMySQL57(v)) if v.major == 5 && v.minor == 7 && v.patch == 20)
        );
    }

    #[test]
    fn txsql8() {
        let p = Product::new("8.0.35-txsql-2.0.0").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::TxSQL8(v)) if v.major == 8 && v.minor == 0 && v.patch == 35)
        );
    }

    #[test]
    fn community8_plain() {
        let p = Product::new("8.0.35").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::Community8(v)) if v.major == 8 && v.minor == 0 && v.patch == 35)
        );
    }

    #[test]
    fn community8_with_suffix() {
        let p = Product::new("8.0.35-0ubuntu0.22.04.1").unwrap();
        assert!(matches!(p, Product::MySQL(MySQL::Community8(v)) if v.patch == 35));
    }

    #[test]
    fn community57_with_log_suffix() {
        let p = Product::new("5.7.44-log").unwrap();
        assert!(
            matches!(p, Product::MySQL(MySQL::TMySQL57(v)) if v.major == 5 && v.minor == 7 && v.patch == 44)
        );
    }

    #[test]
    fn spider_v1() {
        let p = Product::new("5.7.25-tspider-1.0.0-log").unwrap();
        assert!(
            matches!(p, Product::Spider(Spider::V1(v)) if v.major == 1 && v.minor == 0 && v.patch == 0)
        );
    }

    #[test]
    fn spider_v3() {
        let p = Product::new("5.7.25-tspider-3.7.6-log").unwrap();
        assert!(
            matches!(p, Product::Spider(Spider::V3(v)) if v.major == 3 && v.minor == 7 && v.patch == 6)
        );
    }

    #[test]
    fn spider_v4() {
        let p = Product::new("8.0.30-tspider-4.1.0").unwrap();
        assert!(matches!(p, Product::Spider(Spider::V4(v)) if v.major == 4 && v.minor == 1));
    }

    #[test]
    fn tdbctl_v1() {
        let p = Product::new("5.7.20-tdbctl-1.4.0-log").unwrap();
        assert!(matches!(p, Product::TdbCtl(TdbCtl::V1(v)) if v.major == 1 && v.minor == 4));
    }

    #[test]
    fn tdbctl_v2() {
        let p = Product::new("8.0.18-tdbctl-2.0.0").unwrap();
        assert!(matches!(p, Product::TdbCtl(TdbCtl::V2(v)) if v.major == 2 && v.minor == 0));
    }

    // ── Product::new() error cases ──

    #[test]
    fn unsupported_spider_major() {
        assert!(Product::new("5.7.25-tspider-9.0.0").is_err());
    }

    #[test]
    fn unsupported_tdbctl_major() {
        assert!(Product::new("8.0.18-tdbctl-5.0.0").is_err());
    }

    #[test]
    fn unsupported_tmysql_major_minor() {
        assert!(Product::new("8.0.30-tmysql-1.0.0").is_err());
    }

    #[test]
    fn unsupported_txsql_major() {
        assert!(Product::new("5.7.20-txsql-1.0.0").is_err());
    }

    #[test]
    fn unsupported_community_major() {
        assert!(Product::new("9.0.0").is_err());
    }

    #[test]
    fn unsupported_community_5x_minor() {
        assert!(Product::new("5.6.30").is_err());
    }

    #[test]
    fn garbage_input() {
        assert!(Product::new("not-a-version-at-all").is_err());
    }

    #[test]
    fn empty_string() {
        assert!(Product::new("").is_err());
    }

    // ── Product::dialect() ──

    #[test]
    fn dialect_tmysql55_is_57() {
        let p = Product::new("5.5.40-tmysql-1.0.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_tmysql56_is_57() {
        let p = Product::new("5.6.30-tmysql-2.0.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_tmysql57_is_57() {
        let p = Product::new("5.7.20-tmysql-3.3.0-log").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_txsql8_is_80() {
        let p = Product::new("8.0.35-txsql-2.0.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL80);
    }

    #[test]
    fn dialect_community8_is_80() {
        let p = Product::new("8.0.35").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL80);
    }

    #[test]
    fn dialect_community57_is_57() {
        let p = Product::new("5.7.44-log").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_spider_v1_is_57() {
        let p = Product::new("5.7.25-tspider-1.0.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_spider_v3_is_57() {
        let p = Product::new("5.7.25-tspider-3.7.6-log").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_spider_v4_is_80() {
        let p = Product::new("8.0.30-tspider-4.1.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL80);
    }

    #[test]
    fn dialect_tdbctl_v1_is_57() {
        let p = Product::new("5.7.20-tdbctl-1.4.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL57);
    }

    #[test]
    fn dialect_tdbctl_v2_is_80() {
        let p = Product::new("8.0.18-tdbctl-2.0.0").unwrap();
        assert_eq!(p.dialect(), Dialect::MySQL80);
    }

    // ── Edge cases ──

    #[test]
    fn case_insensitive_spider() {
        let p = Product::new("5.7.25-TSpider-3.7.6-LOG").unwrap();
        assert!(matches!(p, Product::Spider(Spider::V3(_))));
    }

    #[test]
    fn case_insensitive_tmysql() {
        let p = Product::new("5.7.20-TMYSQL-3.3.0-LOG").unwrap();
        assert!(matches!(p, Product::MySQL(MySQL::TMySQL57(_))));
    }

    #[test]
    fn case_insensitive_txsql() {
        let p = Product::new("8.0.35-TXSQL-2.0.0").unwrap();
        assert!(matches!(p, Product::MySQL(MySQL::TxSQL8(_))));
    }

    #[test]
    fn case_insensitive_tdbctl() {
        let p = Product::new("8.0.18-TDBCTL-2.0.0").unwrap();
        assert!(matches!(p, Product::TdbCtl(TdbCtl::V2(_))));
    }

    #[test]
    fn different_patch_versions() {
        let p1 = Product::new("8.0.30-txsql-2.0.0").unwrap();
        let p2 = Product::new("8.0.99-txsql-2.5.9").unwrap();
        assert!(matches!(p1, Product::MySQL(MySQL::TxSQL8(v)) if v.patch == 30));
        assert!(matches!(p2, Product::MySQL(MySQL::TxSQL8(v)) if v.patch == 99));
    }

    #[test]
    fn spider_keyword_anywhere_in_string() {
        let p = Product::new("5.7.25-tspider-3.0.0-extra-spider-stuff").unwrap();
        assert!(matches!(p, Product::Spider(Spider::V3(_))));
    }

    #[test]
    fn dialect_display() {
        assert_eq!(format!("{}", Dialect::MySQL57), "MySQL57");
        assert_eq!(format!("{}", Dialect::MySQL80), "MySQL80");
    }
}
