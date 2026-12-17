use clap::{Parser, Subcommand, ValueEnum};

/// 生成配置时使用的预设。
#[derive(Clone, Copy, Debug, PartialEq, Eq, ValueEnum)]
pub enum Preset {
    /// 一次性：resume=false, auto_renew=false，结果表 checksum_once，不可续跑
    Once,
    /// 单据轮次：resume=true, auto_renew=false，结果表 checksum_{ticket_id}
    Ticket,
    /// 日常轮转：resume=true, auto_renew=true，结果表 checksum
    Daily,
}

#[derive(Subcommand, Debug)]
pub enum Command {
    /// 调用平台反向接口生成运行配置并写入当前目录
    #[command(name = "gen-config")]
    GenConfig {
        /// 业务云 ID
        #[arg(long = "bk-cloud-id")]
        bk_cloud_id: u64,
        /// 反向代理 nginx 地址，可重复或逗号分隔
        #[arg(long = "nginx-address", value_delimiter = ',', required = true)]
        nginx_address: Vec<String>,
        /// 实例端口，可重复或逗号分隔；为空时取本机全部实例
        #[arg(long = "port", value_delimiter = ',')]
        port: Vec<u64>,
        /// 配置预设：once（一次性）/ ticket（单据轮次）/ daily（日常轮转）
        #[arg(value_enum, default_value_t = Preset::Daily)]
        preset: Preset,
        /// ticket 预设专用：单据号，结果表为 checksum_{ticket_id}
        #[arg(long)]
        ticket_id: Option<String>,
    },
    /// 向 mysql-crond 重新注册当前实例的定时任务
    #[command(name = "reschedule")]
    Reschedule {
        /// 配置文件路径
        #[arg(short = 'c', long = "config", required = true)]
        config: String,
        /// 操作人
        #[arg(long = "staff", required = true)]
        staff: String,
    },
    /// 向运行中的实例发送 terminate 指令，让其优雅停止
    Terminate,
    /// 生成预设配置模板到标准输出
    #[command(name = "config-template")]
    ConfigTemplate {
        /// 配置预设：once（一次性）/ ticket（单据轮次）/ daily（日常轮转）
        #[arg(value_enum, default_value_t = Preset::Daily)]
        preset: Preset,
        /// ticket 预设专用：单据号，结果表为 checksum_{ticket_id}
        #[arg(long)]
        ticket_id: Option<String>,
    },
    /// 输出建号 / 授权 SQL（纯 GRANT 与 CREATE USER + GRANT 两个版本）
    GrantSql {
        /// 工作空间库名（与 workspace.db 一致）
        #[arg(long, default_value = "infodba_schema")]
        workspace_db: String,
    },
}

#[derive(Parser, Debug)]
#[command(
    about = "MySQL 主从数据一致性校验工具",
    subcommand_negates_reqs = true,
    after_long_help = "\
典型用法：
  # 生成预设配置模板
  mysql-table-checksum config-template daily > config.yml
  mysql-table-checksum config-template once > config.yml
  mysql-table-checksum config-template ticket --ticket-id 123 > config.yml

  # 调用平台反向接口生成本机运行配置（写入当前目录）
  mysql-table-checksum gen-config daily --bk-cloud-id 0 --nginx-address 127.0.0.1:8080
  mysql-table-checksum gen-config ticket --ticket-id 123 --bk-cloud-id 0 --nginx-address 127.0.0.1:8080

  # 输出建号 / 授权 SQL
  mysql-table-checksum grant-sql
  mysql-table-checksum grant-sql --workspace-db infodba_schema

  # 使用配置文件
  mysql-table-checksum -c config.yml

  # 配置文件 + CLI 覆盖密码（避免密码写入文件）
  mysql-table-checksum -c config.yml -p $MYSQL_PASSWORD

  # 断点续跑
  mysql-table-checksum -c config.yml --resume true

  # 向 mysql-crond 重新注册定时任务
  mysql-table-checksum reschedule -c config.yml --staff admin

  # 向运行中的实例发送指令（优雅停止）
  mysql-table-checksum -c config.yml terminate"
)]
pub struct Cli {
    #[command(subcommand)]
    pub command: Option<Command>,
    /// 配置文件路径（除子命令外必填）
    #[arg(short = 'c', long = "config-path", required = true)]
    pub config_path: Option<String>,
    /// MySQL 用户名（覆盖配置文件）
    #[arg(short = 'u', long = "username")]
    pub username: Option<String>,
    /// MySQL 密码（覆盖配置文件）
    #[arg(short = 'p', long = "password")]
    pub password: Option<String>,
    /// 断点续跑（中断后从上次位置继续）
    #[arg(long)]
    pub resume: Option<bool>,
}
