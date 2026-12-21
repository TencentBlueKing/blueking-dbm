use crate::config::human_unit::{
    deserialize_byte_size, deserialize_duration, serialize_byte_size, serialize_duration,
};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::time::Duration;
use strum::{Display, EnumString};

/// 分块方向的取值方式。
#[derive(
    Deserialize, Serialize, Debug, Clone, Copy, PartialEq, Eq, JsonSchema, Display, EnumString,
)]
#[serde(rename_all = "snake_case")]
#[strum(serialize_all = "snake_case")]
pub enum IndexOrder {
    /// 强制升序：按 pt-table-checksum 的方案分块，边界按值升序生成，
    /// 产物可以直接交给 pt-table-sync 修复数据。
    /// 全 ASC 索引正向扫描、全 DESC 索引反向扫描都不产生 filesort；
    /// 只有 ASC/DESC 混合的复合索引无法利用索引顺序，边界查询会退化成 filesort。
    ForceAsc,
    /// 按索引真实方向分块，能利用索引顺序，性能更好。
    /// 结果表 chunk_index 会带上 `:native` 后缀，标记这条边界不是升序语义，
    /// 不能交给 pt-table-sync（它会按升序拼 WHERE，修错行）。
    Native,
}

#[derive(Deserialize, Serialize, Debug, JsonSchema)]
#[serde(default)]
/// 账号所需权限（主从同一套，角色可互切，每个节点都执行）：
///   SELECT             - 读业务表、SHOW TABLE STATUS / SHOW CREATE TABLE
///   PROCESS            - SHOW GLOBAL STATUS 取 Threads_running（限流用）
///   RELOAD             - FLUSH TABLES WITH READ LOCK（对齐快照）
///   REPLICATION CLIENT - SHOW MASTER STATUS / SHOW SLAVE STATUS（取位点）
///   SUPER              - STOP SLAVE / START SLAVE UNTIL（5.x 必需，8.0 可用但已废弃）
/// 建号语句（按版本选一段，库名与 workspace.db 一致）：
///   5.5
///     GRANT SELECT, PROCESS, RELOAD, SUPER, REPLICATION CLIENT ON *.* TO 'checksum_user'@'%' IDENTIFIED BY 'xxx';
///     GRANT ALL ON `infodba_schema`.* TO 'checksum_user'@'%';
///   5.6
///     CREATE USER 'checksum_user'@'%' IDENTIFIED BY 'xxx';
///     GRANT SELECT, PROCESS, RELOAD, SUPER, REPLICATION CLIENT ON *.* TO 'checksum_user'@'%';
///     GRANT ALL ON `infodba_schema`.* TO 'checksum_user'@'%';
///   5.7
///     CREATE USER IF NOT EXISTS 'checksum_user'@'%' IDENTIFIED WITH mysql_native_password BY 'xxx';
///     GRANT SELECT, PROCESS, RELOAD, SUPER, REPLICATION CLIENT ON *.* TO 'checksum_user'@'%';
///     GRANT ALL ON `infodba_schema`.* TO 'checksum_user'@'%';
///   8.0
///     CREATE USER IF NOT EXISTS 'checksum_user'@'%' IDENTIFIED WITH mysql_native_password BY 'xxx';
///     GRANT SELECT, PROCESS, RELOAD, SUPER, REPLICATION CLIENT ON *.* TO 'checksum_user'@'%';
///     GRANT ALL ON `infodba_schema`.* TO 'checksum_user'@'%';
/// 注：8.0 若不想给 SUPER，可改用动态权限 REPLICATION_SLAVE_ADMIN。
pub struct ChecksumConfig {
    /// bk_biz_id - 业务 ID
    /// cluster - 集群信息：id / immute_domain
    /// inner_role - 实例角色：master / slave / repeater
    /// schedule - 调度表达式
    /// api_url - 平台接口地址
    /// enable     - 例行校验总开关（默认 true）；false 时不跑校验、不动结果表与进度表，
    ///              只在 `*_history` 写一行标记记录（DBHA 切换前置检查要求最近有成功结果）
    /// resume     - 断点续跑：中断后从上次位置继续
    /// with_crc   - 是否计算 CRC 校验和（关闭则仅比对行数）
    /// with_jitter_sleep - 启动时是否做错峰 sleep（默认 true；false 时立即开始校验）
    /// keep_all_result - 结果表是否记录一致的（默认 false 只记录不一致）
    /// keep_iter_db - 完成后是否保留 SQLite iter db（默认 false，调试用；
    ///               auto_renew=true 时强制保留，否则 auto_renew 无法生效）
    /// synced     - 源和目标是否有同步关系，影响快照对齐策略
    /// stoppable  - 允许被外部指令停止（通过 control socket 发送 terminate）
    /// username   - MySQL 用户名（默认 checksum_user，也可通过 -u 命令行参数覆盖）
    /// password   - MySQL 密码（默认 checksum_user，建议通过 -p 命令行参数传入，避免明文写入文件）
    /// chunk_size - chunk 目标大小（默认 50MB），内部通过 AVG_ROW_LENGTH 换算成行数来分块
    /// auto_renew - 每轮结束后把结果归档到 *_history 并清空结果表，随后自动开始下一轮
    ///              （要求 resume=true，默认 false）
    /// re_split   - target 执行超过此时间的 chunk 会在 source 端被拆分（默认 1500ms，最小 500ms）
    /// re_split_factor - 再切分的安全系数 (默认 1.5)
    /// timeout    - 全局超时时间
    /// index_order - 分块方向：force_asc（默认，与 pt-table-checksum 一致，产物可交给
    ///               pt-table-sync；索引方向混合时会走 filesort）| native（按索引真实方向，
    ///               性能更好，但结果表 chunk_index 带 `:native` 后缀，产物不能交给 pt-table-sync）
    pub bk_biz_id: i64,
    pub cluster: Cluster,
    pub inner_role: InnerRole,
    pub schedule: String,
    pub api_url: String,
    pub enable: bool,
    pub resume: bool,
    pub auto_renew: bool,
    pub with_crc: bool,
    pub with_jitter_sleep: bool,
    pub keep_all_result: bool,
    pub keep_iter_db: bool,
    pub synced: bool,
    pub stoppable: bool,
    /// 分块方向。force_asc（默认）与 pt-table-checksum 一致，产物可交给
    /// pt-table-sync，代价是索引方向混合（同时含 ASC 和 DESC 列）时会走 filesort；
    /// native 按索引真实方向分块，性能更好，但结果表 chunk_index 带 `:native`
    /// 后缀，产物不能交给 pt-table-sync。
    pub index_order: IndexOrder,
    pub username: String,
    pub password: String,
    #[serde(
        deserialize_with = "deserialize_byte_size",
        serialize_with = "serialize_byte_size"
    )]
    #[schemars(with = "String")]
    pub chunk_size: u64,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub re_split: Duration,
    pub re_split_factor: f64,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub timeout: Duration,
    // ── 复合类型 ────────────────────────────────────────────────
    /// ============================================================
    /// 源端地址（host + port）
    /// 主目标端地址（host + port）, 通常是 standby slave
    /// 其他目标端地址（可选，仅 filter 模式支持多目标）
    pub source: Address,
    pub lead_target: TargetAddress,
    pub other_targets: Vec<TargetAddress>,
    /// ============================================================
    pub workspace: Workspace,
    /// ============================================================
    /// 过滤规则
    /// databases / tables           - 白名单（为空则校验所有）
    /// ignore_databases / ignore_tables - 黑名单（优先级高于白名单，会与内置默认值合并）
    /// *_regex                      - 正则白/黑名单
    pub filter_config: FilterConfig,
    /// ============================================================
    /// 表名映射（设置后自动进入 table-map 模式，此时 other_targets 必须为空）
    /// 每项包含 source 和 target，格式为 db.tbl
    pub table_map_config: Option<Vec<TableMapEntry>>,
    /// ============================================================
    /// 快照对齐参数（synced=true 时生效）
    /// lock_wait_timeout        - LOCK TABLES 的等待超时
    /// wait_slave_until_timeout - 等待从库追上主库的超时
    /// re_align_interval        - 每隔多久重新对齐一次快照
    /// commit_timeout           - 提交事务的超时
    /// stop_slave_wait_timeout  - 停止从库复制的等待超时
    pub align_snapshot: AlignSnapshot,
    /// ============================================================
    /// 负载控制, 过载时会暂停在 source 的校验
    /// wait_timeout            - 等待恢复时间
    /// thread_running          - 活跃连接数
    pub throttle: Throttle,
    pub log_config: LogConfig,
}

impl Default for ChecksumConfig {
    fn default() -> Self {
        Self {
            bk_biz_id: 0,
            cluster: Cluster::default(),
            inner_role: InnerRole::Master,
            schedule: String::new(),
            api_url: String::new(),
            enable: true,
            resume: false,
            auto_renew: false,
            with_crc: true,
            with_jitter_sleep: true,
            keep_all_result: false,
            keep_iter_db: false,
            synced: true,
            stoppable: true,
            index_order: IndexOrder::ForceAsc,
            username: "checksum_user".to_string(),
            password: "checksum_user".to_string(),
            chunk_size: 50 * 1024 * 1024, // 50MB
            re_split: Duration::from_millis(1500),
            re_split_factor: 1.5,
            timeout: Duration::from_hours(2),
            source: Address::default(),
            lead_target: TargetAddress::default(),
            other_targets: Vec::new(),
            workspace: Workspace::default(),
            filter_config: FilterConfig::default(),
            table_map_config: None,
            align_snapshot: AlignSnapshot::default(),
            log_config: LogConfig::default(),
            throttle: Throttle::default(),
        }
    }
}

/// 集群信息。
#[derive(Deserialize, Serialize, Debug, Clone, Default, JsonSchema)]
pub struct Cluster {
    pub id: i64,
    pub immute_domain: String,
}

/// 实例角色。
#[derive(
    Deserialize,
    Serialize,
    Debug,
    Clone,
    Copy,
    PartialEq,
    Eq,
    Default,
    JsonSchema,
    Display,
    EnumString,
)]
#[serde(rename_all = "lowercase")]
#[strum(serialize_all = "lowercase")]
pub enum InnerRole {
    #[default]
    Master,
    Slave,
    Repeater,
}

#[derive(Deserialize, Serialize, Debug, Clone, Default, JsonSchema)]
pub struct Address {
    pub host: String,
    pub port: u64,
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct Workspace {
    pub db: String,
    pub chunk_iter_tbl: String,
    pub result_tbl: String,
}
impl Default for Workspace {
    fn default() -> Self {
        Self {
            db: "infodba_schema".to_string(),
            chunk_iter_tbl: "chunk_iter".to_string(),
            result_tbl: "checksum".to_string(),
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
#[serde(default)]
pub struct FilterConfig {
    pub databases: Vec<String>,
    pub tables: Vec<String>,
    pub ignore_databases: Vec<String>,
    pub ignore_tables: Vec<String>,
    pub databases_regex: Option<String>,
    pub tables_regex: Option<String>,
    pub ignore_databases_regex: Option<String>,
    pub ignore_tables_regex: Option<String>,
}

impl Default for FilterConfig {
    fn default() -> Self {
        Self {
            databases: vec![],
            tables: vec![],
            ignore_databases: vec![
                // DBM 平台默认
                "mysql".into(),
                "test".into(),
                "db_infobase".into(),
                "information_schema".into(),
                "performance_schema".into(),
                "sys".into(),
                "infodba_schema".into(),
                // pt-table-checksum 硬编码（database_is_allowed:8088）
                "lost+found".into(),
                "percona_schema".into(),
            ],
            ignore_tables: vec![
                // pt-table-checksum 硬编码（table_is_allowed:8130-8137）
                // 即使用户把 mysql 加进 databases 白名单，这些表也不应被校验
                "mysql.general_log".into(),
                "mysql.gtid_executed".into(),
                "mysql.innodb_index_stats".into(),
                "mysql.innodb_table_stats".into(),
                "mysql.slave_master_info".into(),
                "mysql.slave_relay_log_info".into(),
                "mysql.slave_worker_info".into(),
                "mysql.slow_log".into(),
            ],
            databases_regex: None,
            tables_regex: None,
            ignore_databases_regex: Some("stage_truncate.*|.*rollback|bak_.*".into()),
            ignore_tables_regex: None,
        }
    }
}

impl FilterConfig {
    pub fn merge_config(&mut self, another: &FilterConfig) {
        self.databases.extend(another.databases.iter().cloned());
        self.tables.extend(another.tables.iter().cloned());
        self.ignore_databases
            .extend(another.ignore_databases.iter().cloned());
        self.ignore_tables
            .extend(another.ignore_tables.iter().cloned());
        self.databases_regex =
            self.merge_option_string(&self.databases_regex, &another.databases_regex);
        self.tables_regex = self.merge_option_string(&self.tables_regex, &another.tables_regex);
        self.ignore_databases_regex = self.merge_option_string(
            &self.ignore_databases_regex,
            &another.ignore_databases_regex,
        );
        self.ignore_tables_regex =
            self.merge_option_string(&self.ignore_tables_regex, &another.ignore_tables_regex);
    }
    /// 将 workspace 自身的表加入 ignore_tables（pt 做法：--replicate 表塞进 ignore-tables）。
    /// chunk_iter 已迁移到 SQLite，只需排除 MySQL result 表。
    pub fn inject_workspace_tables(&mut self, ws: &Workspace) {
        self.ignore_tables
            .push(format!("{}.{}", ws.db, ws.result_tbl));
    }

    fn merge_option_string(&self, s: &Option<String>, a: &Option<String>) -> Option<String> {
        match (s, a) {
            (Some(s), Some(a)) => Some(format!("{s}|{a}")),
            (None, Some(_)) => a.clone(),
            _ => s.clone(),
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct TableMapEntry {
    pub source: String,
    pub target: String,
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct AlignSnapshot {
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub lock_wait_timeout: Duration,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub wait_slave_until_timeout: Duration,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub re_align_interval: Duration,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub commit_timeout: Duration,
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub stop_slave_wait_timeout: Duration,
}

impl Default for AlignSnapshot {
    fn default() -> Self {
        Self {
            lock_wait_timeout: Duration::from_secs(2),
            wait_slave_until_timeout: Duration::from_secs(10),
            re_align_interval: Duration::from_mins(30),
            commit_timeout: Duration::from_secs(2),
            stop_slave_wait_timeout: Duration::from_secs(2),
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct Throttle {
    #[serde(
        deserialize_with = "deserialize_duration",
        serialize_with = "serialize_duration"
    )]
    #[schemars(with = "String")]
    pub wait_timeout: Duration,
    pub metrics: ThrottleMetrics,
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct ThrottleMetrics {
    #[schemars(with = "String")]
    pub thread_running: u64,
}

impl Default for Throttle {
    fn default() -> Self {
        Self {
            wait_timeout: Duration::from_secs(30),
            metrics: ThrottleMetrics { thread_running: 25 },
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone, JsonSchema)]
pub struct LogConfig {
    pub level: String,
    pub path: String,
    pub to_console: bool,
}

impl Default for LogConfig {
    fn default() -> Self {
        Self {
            level: "info".to_string(),
            path: "logs".to_string(),
            to_console: false,
        }
    }
}

#[derive(Deserialize, Serialize, Debug, Clone, Default, JsonSchema)]
pub struct TargetAddress {
    #[serde(flatten)]
    pub addr: Address,
    pub dts_master_addr: Option<Address>,
}

#[cfg(test)]
mod tests {
    use super::*;

    // ── IndexOrder ───────────────────────────────────────────────

    #[test]
    fn index_order_display_matches_serde_name() {
        // 配置文件里写的是 serde 名字，写进 SQLite 进度表的是 Display。
        // 两者一旦不一致，config-template 生成的配置就无法通过 resume 校验。
        assert_eq!(IndexOrder::ForceAsc.to_string(), "force_asc");
        assert_eq!(IndexOrder::Native.to_string(), "native");
    }

    #[test]
    fn index_order_parses_from_config_string() {
        let parsed: IndexOrder = serde_yml::from_str("native").unwrap();
        assert_eq!(parsed, IndexOrder::Native);

        let parsed: IndexOrder = serde_yml::from_str("force_asc").unwrap();
        assert_eq!(parsed, IndexOrder::ForceAsc);

        let cfg: ChecksumConfig = serde_yml::from_str("index_order: native").unwrap();
        assert_eq!(cfg.index_order, IndexOrder::Native);
    }

    #[test]
    fn index_order_defaults_to_force_asc() {
        assert_eq!(ChecksumConfig::default().index_order, IndexOrder::ForceAsc);

        // 配置里不写这一项时也要落到 force_asc
        let cfg: ChecksumConfig = serde_yml::from_str("{}").unwrap();
        assert_eq!(cfg.index_order, IndexOrder::ForceAsc);
    }

    // ── FilterConfig::merge_config ──────────────────────────────

    #[test]
    fn merge_config_preserves_default_ignore_databases() {
        let mut base = FilterConfig::default();
        let user = FilterConfig {
            ignore_databases: vec!["custom_db".into()],
            ..FilterConfig {
                databases: vec![],
                tables: vec![],
                ignore_databases: vec![],
                ignore_tables: vec![],
                databases_regex: None,
                tables_regex: None,
                ignore_databases_regex: None,
                ignore_tables_regex: None,
            }
        };
        base.merge_config(&user);
        assert!(base.ignore_databases.contains(&"mysql".to_string()));
        assert!(base.ignore_databases.contains(&"lost+found".to_string()));
        assert!(
            base.ignore_databases
                .contains(&"percona_schema".to_string())
        );
        assert!(base.ignore_databases.contains(&"custom_db".to_string()));
    }

    #[test]
    fn merge_config_preserves_default_ignore_tables() {
        let mut base = FilterConfig::default();
        let user = FilterConfig {
            ignore_tables: vec!["mydb.skip_me".into()],
            ..FilterConfig {
                databases: vec![],
                tables: vec![],
                ignore_databases: vec![],
                ignore_tables: vec![],
                databases_regex: None,
                tables_regex: None,
                ignore_databases_regex: None,
                ignore_tables_regex: None,
            }
        };
        base.merge_config(&user);
        assert!(
            base.ignore_tables
                .contains(&"mysql.general_log".to_string())
        );
        assert!(base.ignore_tables.contains(&"mysql.slow_log".to_string()));
        assert!(base.ignore_tables.contains(&"mydb.skip_me".to_string()));
    }

    #[test]
    fn merge_config_combines_regex() {
        let mut base = FilterConfig::default();
        let user = FilterConfig {
            ignore_databases_regex: Some("^tmp_.*".into()),
            ..FilterConfig {
                databases: vec![],
                tables: vec![],
                ignore_databases: vec![],
                ignore_tables: vec![],
                databases_regex: None,
                tables_regex: None,
                ignore_databases_regex: None,
                ignore_tables_regex: None,
            }
        };
        base.merge_config(&user);
        let merged = base.ignore_databases_regex.unwrap();
        assert!(merged.contains("stage_truncate"));
        assert!(merged.contains("^tmp_.*"));
        assert!(merged.contains('|'));
    }

    #[test]
    fn merge_config_user_only_regex() {
        let mut base = FilterConfig {
            ignore_databases_regex: None,
            ..FilterConfig::default()
        };
        let user = FilterConfig {
            ignore_databases_regex: Some("^test_.*".into()),
            ..FilterConfig {
                databases: vec![],
                tables: vec![],
                ignore_databases: vec![],
                ignore_tables: vec![],
                databases_regex: None,
                tables_regex: None,
                ignore_databases_regex: None,
                ignore_tables_regex: None,
            }
        };
        base.merge_config(&user);
        assert_eq!(base.ignore_databases_regex.unwrap(), "^test_.*");
    }

    #[test]
    fn merge_config_empty_user_keeps_defaults() {
        let mut base = FilterConfig::default();
        let user = FilterConfig {
            databases: vec![],
            tables: vec![],
            ignore_databases: vec![],
            ignore_tables: vec![],
            databases_regex: None,
            tables_regex: None,
            ignore_databases_regex: None,
            ignore_tables_regex: None,
        };
        let expected_ignore_dbs = base.ignore_databases.clone();
        let expected_ignore_tbls = base.ignore_tables.clone();
        base.merge_config(&user);
        assert_eq!(base.ignore_databases, expected_ignore_dbs);
        assert_eq!(base.ignore_tables, expected_ignore_tbls);
    }

    // ── workspace 表注入 ────────────────────────────────────────

    #[test]
    fn workspace_tables_injected_into_ignore() {
        let mut fc = FilterConfig::default();
        let ws = Workspace::default();
        fc.inject_workspace_tables(&ws);
        assert!(
            fc.ignore_tables
                .contains(&"infodba_schema.checksum".to_string())
        );
        // chunk_iter 已迁移到本地 SQLite，不再注入 ignore_tables
    }

    #[test]
    fn workspace_tables_custom_names() {
        let mut fc = FilterConfig::default();
        let ws = Workspace {
            db: "mydb".into(),
            chunk_iter_tbl: "my_plan".into(),
            result_tbl: "my_result".into(),
        };
        fc.inject_workspace_tables(&ws);
        assert!(fc.ignore_tables.contains(&"mydb.my_result".to_string()));
        // chunk_iter 已迁移到本地 SQLite，不再注入 ignore_tables
    }

    // ── #[serde(default)] 验证 ──────────────────────────────────

    #[test]
    fn filter_config_partial_yaml_uses_defaults() {
        let yaml = r#"
ignore_databases:
  - my_custom_db
"#;
        let fc: FilterConfig = serde_yml::from_str(yaml).unwrap();
        // 显式指定的字段用 YAML 的值
        assert_eq!(fc.ignore_databases, vec!["my_custom_db".to_string()]);
        // 未指定的字段用 FilterConfig::default()
        assert!(fc.databases.is_empty());
        assert!(fc.tables.is_empty());
        // ignore_tables 未指定 → 用 default 的 8 张 mysql.* 表
        assert!(fc.ignore_tables.contains(&"mysql.general_log".to_string()));
        assert!(fc.databases_regex.is_none());
    }

    #[test]
    fn filter_config_empty_yaml_uses_all_defaults() {
        let yaml = "{}";
        let fc: FilterConfig = serde_yml::from_str(yaml).unwrap();
        assert!(fc.ignore_databases.contains(&"mysql".to_string()));
        assert!(fc.ignore_databases.contains(&"lost+found".to_string()));
        assert!(fc.ignore_tables.contains(&"mysql.general_log".to_string()));
    }

    // ── TargetAddress ───────────────────────────────────────────

    #[test]
    fn target_address_parses_flat_host_port() {
        // 配置文件里 host/port 是平铺的（flatten），没有单独的 addr 一层
        let t: TargetAddress = serde_yml::from_str("host: \"192.168.0.2\"\nport: 3306\n").unwrap();
        assert_eq!(t.addr.host, "192.168.0.2");
        assert_eq!(t.addr.port, 3306);
        assert!(t.dts_master_addr.is_none());
    }

    #[test]
    fn target_address_parses_optional_dts_master_addr() {
        let yaml = r#"
host: "192.168.0.2"
port: 3306
dts_master_addr:
  host: "192.168.9.9"
  port: 18301
"#;
        let t: TargetAddress = serde_yml::from_str(yaml).unwrap();
        assert_eq!(t.addr.host, "192.168.0.2");
        assert_eq!(t.addr.port, 3306);
        let dts = t.dts_master_addr.expect("dts_master_addr 应被解析出来");
        assert_eq!(dts.host, "192.168.9.9");
        assert_eq!(dts.port, 18301);
    }

    #[test]
    fn target_address_serializes_flat_and_round_trips() {
        // config-template 生成的就是这个结构，flatten 必须双向生效：
        // 序列化若多套一层 `addr:`，生成的配置就再也读不回来了
        let t = TargetAddress {
            addr: Address {
                host: "192.168.0.2".to_string(),
                port: 3306,
            },
            dts_master_addr: Some(Address {
                host: "192.168.9.9".to_string(),
                port: 18301,
            }),
        };

        let yaml = serde_yml::to_string(&t).unwrap();
        assert!(
            !yaml.lines().any(|l| l.trim_start().starts_with("addr:")),
            "flatten 失效，多套了一层 addr:\n{yaml}"
        );

        let back: TargetAddress = serde_yml::from_str(&yaml).unwrap();
        assert_eq!(back.addr.host, "192.168.0.2");
        assert_eq!(back.addr.port, 3306);
        assert_eq!(back.dts_master_addr.unwrap().port, 18301);
    }

    #[test]
    fn target_address_default_has_no_dts() {
        let t = TargetAddress::default();
        assert!(t.addr.host.is_empty());
        assert_eq!(t.addr.port, 0);
        assert!(t.dts_master_addr.is_none());
    }

    #[test]
    fn config_parses_lead_and_other_targets_with_dts() {
        let yaml = r#"
synced: true
lead_target:
  host: "192.168.0.2"
  port: 3306
  dts_master_addr:
    host: "192.168.9.9"
    port: 18301
other_targets:
  - host: "192.168.0.3"
    port: 3306
  - host: "192.168.0.4"
    port: 3306
    dts_master_addr:
      host: "192.168.9.8"
      port: 18301
"#;
        let cfg: ChecksumConfig = serde_yml::from_str(yaml).unwrap();

        assert_eq!(cfg.lead_target.addr.host, "192.168.0.2");
        assert_eq!(cfg.lead_target.dts_master_addr.unwrap().port, 18301);

        assert_eq!(cfg.other_targets.len(), 2);
        // 第一个 target 没配 dts → 走原生复制
        assert!(cfg.other_targets[0].dts_master_addr.is_none());
        assert_eq!(cfg.other_targets[1].addr.port, 3306);
        assert_eq!(
            cfg.other_targets[1].dts_master_addr.as_ref().unwrap().host,
            "192.168.9.8"
        );
    }

    // ── config.example.yml ─────────────────────────────────────

    #[test]
    fn example_config_loads_and_validates() {
        // 示例配置是对外文档的一部分，字段改名 / 结构变更后若忘了同步，
        // 用户照着抄下来的配置会直接启动失败
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/config.example.yml");
        let raw = std::fs::read_to_string(path).expect("read config.example.yml");
        let cfg: ChecksumConfig = serde_yml::from_str(&raw).expect("parse config.example.yml");

        assert_eq!(cfg.lead_target.addr.host, "192.168.0.2");
        assert_eq!(cfg.lead_target.addr.port, 3306);
        assert!(cfg.lead_target.dts_master_addr.is_none());
        assert_eq!(cfg.other_targets.len(), 1);
        assert_eq!(cfg.other_targets[0].addr.host, "192.168.0.3");

        crate::config::validator::validate(&cfg).expect("config.example.yml 应通过校验");
    }
}
