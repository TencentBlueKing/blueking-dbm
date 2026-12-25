use crate::cancel::cancel_token;
use crate::config;
use crate::db::version::{Dialect, Product};
use sqlx::mysql::{MySqlConnectOptions, MySqlPoolOptions};
use sqlx::pool::PoolConnection;
use sqlx::{AssertSqlSafe, ConnectOptions, MySql, Pool};
use std::fmt::Formatter;
use std::time::Duration;
use tracing::{debug, error, info, instrument};

/// 建库/建表 DDL 的超时时间。
///
/// 外部持有 `FLUSH TABLES WITH READ LOCK` 或长事务占着元数据锁时，DDL 会一直等下去
/// （MySQL `lock_wait_timeout` 默认 1 年），程序卡死在启动阶段又看不到原因；
/// 超时后直接失败并说明可能被谁阻塞。
const DDL_TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Clone, Debug)]
pub struct DtsTaskMeta {
    pub task_name: String,
    pub source_name: String,
}

#[derive(Clone, Debug)]
pub struct WrapPool {
    pub pool: Pool<MySql>,
    pub host: String,
    pub port: u64,
    /// `@@server_id`：同一台物理机多实例 / 多网卡时，host:port 不足以区分实例。
    pub server_id: u64,
    /// `@@hostname`：同上，报错和日志里带上，便于人工定位。
    pub hostname: String,
    pub raw_version: String,
    pub product: Product,
    pub dialect: Dialect,
    pub dts_master_addr: Option<config::model::Address>,
    pub dts_task: Option<DtsTaskMeta>,
}

impl WrapPool {
    #[instrument(skip_all, fields(host = %address.host, port = address.port, username = username), ret(level = "debug"), err)]
    async fn new(
        address: &config::model::Address,
        username: &str,
        password: &str,
    ) -> anyhow::Result<Self> {
        let opts: MySqlConnectOptions = MySqlConnectOptions::new()
            .host(&address.host)
            .port(address.port as u16)
            .username(username)
            .password(password)
            .disable_statement_logging();
        // 每条连接建好都要跑一遍三条 SET，日志合并成一条 debug：
        // info 级每连接打三行，既看不出是哪台实例，也没有信息量。
        let label = format!("{}:{}", address.host, address.port);
        let session_label = label.clone();
        let pool = MySqlPoolOptions::new()
            .acquire_timeout(Duration::from_secs(2))
            .max_connections(5)
            .min_connections(5)
            .after_connect(move |conn, _meta| {
                let label = session_label.clone();
                Box::pin(async move {
                    sqlx::query("SET SESSION time_zone = '+00:00'")
                        .execute(&mut *conn)
                        .await
                        .inspect_err(|e| error!("{label}: set time_zone to utc failed: {e}"))?;
                    sqlx::query("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                        .execute(&mut *conn)
                        .await
                        .inspect_err(|e| {
                            error!("{label}: set transaction isolation level failed: {e}")
                        })?;
                    sqlx::query("SET SESSION sql_log_bin = 0")
                        .execute(&mut *conn)
                        .await
                        .inspect_err(|e| error!("{label}: disable binlog failed: {e}"))?;
                    debug!("{label}: session ready (tz=utc, repeatable read, sql_log_bin=0)");
                    Ok(())
                })
            })
            .connect_with(opts)
            .await
            .inspect(|_| info!("connected to mysql {label}"))
            .inspect_err(|e| error!("connect to mysql {label} failed: {e}"))?;

        // 顺手把实例身份（server_id / hostname）取回来：日志和报错里带上，
        // 否则同一台物理机多实例、或同机多网卡时只凭 host:port 无法区分。
        let (raw_version, server_id, hostname): (String, u64, String) =
            sqlx::query_as("SELECT VERSION(), @@server_id, @@hostname")
                .fetch_one(&pool)
                .await
                .inspect_err(|e| error!("query raw version failed: {e}"))?;
        let product = Product::new(&raw_version)?;
        let dialect = product.dialect();

        Ok(Self {
            pool,
            host: address.host.clone(),
            port: address.port,
            server_id,
            hostname,
            raw_version,
            product,
            dialect,
            dts_master_addr: None,
            dts_task: None,
        })
    }

    pub async fn new_source(
        source: &config::model::Address,
        username: &str,
        password: &str,
    ) -> anyhow::Result<Self> {
        Self::new(source, username, password).await
    }
    pub async fn new_target(
        target: &config::model::TargetAddress,
        username: &str,
        password: &str,
    ) -> anyhow::Result<Self> {
        let mut pool = Self::new(&target.addr, username, password).await?;
        pool.dts_master_addr = target.dts_master_addr.clone();
        Ok(pool)
    }

    #[instrument(skip_all, fields(host = &self.host, port = self.port), ret(level = "debug"), err)]
    pub async fn get_wcs(&self) -> anyhow::Result<WrapConn> {
        let mut conn = self.pool.acquire().await?;
        let (conn_id,): (u64,) = sqlx::query_as("SELECT CONNECTION_ID()")
            .fetch_one(&mut *conn)
            .await
            .inspect_err(|e| error!("query connection_id failed: {e}"))?;
        Ok(WrapConn {
            conn,
            conn_id,
            host: self.host.clone(),
            port: self.port,
            pool: self.pool.clone(),
            dialect: self.dialect,
            dts_master_addr: self.dts_master_addr.clone(),
            dts_task: self.dts_task.clone(),
        })
    }

    /// 需要同步给下游的 DDL：临时打开 binlog，执行完恢复 sql_log_bin=0。
    ///
    /// 池连接在 after_connect 里统一关了 binlog，结果表的数据写入不该复制；
    /// 但结果库表 DDL 必须写 binlog 复制到下游。
    ///
    /// 典型场景：A→B→C 链式复制，校验 A-B 时 B 上建结果库表若不写 binlog，
    /// B→C 同步到该表的行事件时 C 上没有这张表，会直接报
    /// `Table 'infodba_schema.checksum_xxx' doesn't exist` 导致 B-C 复制失败。
    pub async fn exec_ddl_with_binlog(&self, sql: &str) -> anyhow::Result<()> {
        let mut conn = self.pool.acquire().await?;
        sqlx::query("SET SESSION sql_log_bin = 1")
            .execute(&mut *conn)
            .await?;
        let res = tokio::select! {
            res = tokio::time::timeout(
                DDL_TIMEOUT,
                sqlx::query(AssertSqlSafe(sql.to_string())).execute(&mut *conn),
            ) => res,
            _ = cancel_token().cancelled() => {
                // 取消后连接上还有未读完的 DDL 结果，且 sql_log_bin=1，不能还回池里
                conn.close_on_drop();
                anyhow::bail!("DDL cancelled on {}:{}: {sql}", self.host, self.port);
            }
        };
        let res = match res {
            Ok(res) => res,
            Err(_) => {
                // 超时的连接还卡在 DDL 上（结果未读且 sql_log_bin=1），不能还回池里
                conn.close_on_drop();
                anyhow::bail!(
                    "DDL timeout after {DDL_TIMEOUT:?} on {}:{}: {sql}\n  \
                     DDL may be blocked by FLUSH TABLES WITH READ LOCK or a metadata lock \
                     held by an uncommitted transaction; check processlist",
                    self.host,
                    self.port
                );
            }
        };
        // 恢复失败就把连接丢掉，防止 sql_log_bin=1 的连接回到池里
        if sqlx::query("SET SESSION sql_log_bin = 0")
            .execute(&mut *conn)
            .await
            .is_err()
        {
            conn.close_on_drop();
        }
        res?;
        Ok(())
    }
}

pub struct WrapConn {
    pub host: String,
    pub port: u64,
    /// 当前物理连接。与 `conn_id` 必须始终配对，换连接请用 [`WrapConn::reconnect`]。
    pub(crate) conn: PoolConnection<MySql>,
    /// 上述连接的 `CONNECTION_ID()`。`align` 的兜底靠它发 `KILL`，
    /// 单独换连接而忘了刷新它，就会杀掉别的会话。
    pub(crate) conn_id: u64,
    pub pool: Pool<MySql>,
    pub dialect: Dialect,
    pub dts_master_addr: Option<config::model::Address>,
    /// 该 target 经 DTS 同步时对应的任务；与 `WrapPool::dts_task` 一样，
    /// 在 `get_wcs` 时拷一份快照，因此必须在 `resolve_dts_meta` 之后才取连接。
    pub dts_task: Option<DtsTaskMeta>,
}

impl WrapConn {
    /// 换一条物理连接并同步刷新 `conn_id`。
    ///
    /// 旧连接不要还回池：调用方通常是在它被 `KILL` 之后才重建，
    /// 这种连接状态已经不可信，直接丢弃。
    pub async fn reconnect(&mut self) -> anyhow::Result<()> {
        self.conn.close_on_drop();
        self.conn = self.pool.acquire().await?;
        let (id,): (u64,) = sqlx::query_as("SELECT CONNECTION_ID()")
            .fetch_one(&mut *self.conn)
            .await?;
        self.conn_id = id;
        Ok(())
    }
}

impl std::fmt::Debug for WrapConn {
    fn fmt(&self, f: &mut Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WrapConn")
            .field("host", &self.host)
            .field("port", &self.port)
            .field("conn_id", &self.conn_id)
            .field("dialect", &self.dialect)
            .field("dts_master_addr", &self.dts_master_addr)
            .field("dts_task", &self.dts_task)
            .finish()
    }
}
