// Package cst TODO
package cst

import (
	"time"

	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
)

const (
	// BackupGrant TODO
	BackupGrant = "grant"
	// BackupSchema TODO
	BackupSchema = "schema"
	// BackupData TODO
	BackupData = "data"
	// BackupAll 相当于 data,schema,grant
	BackupAll = "all"
	// BackupNone 不备份任何内容
	BackupNone = "none"
)

const (
	StorageEngineRocksdb = "rocksdb"
	StorageEngineTokudb  = "tokudb"
)

// backup role: dbm-services/mysql/db-tools/dbactuator/pkg/core/cst/mysql.go
const (
	// RoleMaster lower case
	RoleMaster = "master"
	// RoleSlave TODO
	RoleSlave = "slave"
	// RoleRepeater TODO
	RoleRepeater = "repeater"
)

const (
	BackupPhysical = "physical"
	BackupLogical  = "logical"
	// BackupTypeAuto 自动选择备份方式
	// 磁盘空间数据量大于 BackupTypeAutoDataSizeGB ，物理备份
	// glibc 版本小于 2.14，物理备份
	BackupTypeAuto           = "auto"
	BackupTypeAutoDataSizeGB = 300
)

const (
	// LogicalMysqldumpYes backup_type=logical时，使用 mysqldump
	LogicalMysqldumpYes = "yes"
	// LogicalMysqldumpNo backup_type=logical时，不使用 mysqldump，即使用 mydumper
	LogicalMysqldumpNo = "no"
	// LogicalMysqldumpAuto backup_type=logical时，自动根据数据量、兼容性、glibc版本选择是用 mydumper 还是 mysqldump
	LogicalMysqldumpAuto = "auto"
)

// Public.SlaveConsistencyMethod 的取值
// slave 上备份获取一致性位点的处理方式，物理备份、逻辑备份共用，每种备份方式只应用自己支持的取值
const (
	// SlaveConsistencySingleSqlThread 备份期间临时改成单线程复制(备份开始到备份结束全程)，xtrabackup、mydumper 都支持
	// 仅在 slave 多线程复制时生效，不区分是否开启 gtid
	SlaveConsistencySingleSqlThread = "single_sql_thread_on_mts"
	// SlaveConsistencySingleSqlThreadOnDemand 默认值。和 single_sql_thread_on_mts 一样备份期间临时改成单线程复制，xtrabackup、mydumper 都支持
	// 但仅在 slave 多线程复制且未开启 gtid 时生效(即 xtrabackup --slave-info 会报错的场景)。
	// 开启 gtid 时不改复制模式，备份里的 gtid set 准确，file/pos 可能不准，恢复时需要用 gtid 建立复制
	SlaveConsistencySingleSqlThreadOnDemand = "single_sql_thread_on_demand"
	// SlaveConsistencyStopSqlThread 仅在 slave 多线程复制时生效，不区分是否开启 gtid。xtrabackup 加 --safe-slave-backup，
	// copy 完物理文件后，获取一致性位点时短时间 stop sql_thread (8.0好像有变化?)
	SlaveConsistencyStopSqlThread = "stop_sql_thread_on_mts"
	// SlaveConsistencyStopSqlThreadFromBeginning 备份开始前 stop sql_thread(整个备份期间保持停止)，备份结束后启动
	// 配合 xtrabackup --no-lock，在不加任何锁的情况下完成一致性备份
	// sql_thread 停止后备份在任何复制模式下都是一致的，所以不要求是多线程复制
	SlaveConsistencyStopSqlThreadFromBeginning = "stop_sql_thread_from_beginning"
)

const (
	// WrapperRemote TODO
	WrapperRemote = "mysql"
	// WrapperRemoteSlave TODO
	WrapperRemoteSlave = "mysql_slave"
	// WrapperSpider TODO
	WrapperSpider      = "SPIDER"
	WrapperSpiderSlave = "SPIDER_SLAVE"
	// WrapperTdbctl TODO
	WrapperTdbctl = "TDBCTL"
	// ServerNamePrefix TODO
	ServerNamePrefix       = "SPT"
	BackupRoleSpiderSlave  = cst.BackupRoleSpiderSlave
	BackupRoleSpiderMnt    = cst.BackupRoleSpiderMnt
	BackupRoleTdbctl       = cst.BackupRoleTdbctl
	BackupRoleSpiderMaster = cst.BackupRoleSpiderMaster
)

// INFODBA_SCHEMA TODO
const INFODBA_SCHEMA = "infodba_schema"

// SysDbsExcludeForFull we backup infodba_schema for full backup
var SysDbsExcludeForFull = []string{"mysql", "sys", "test", "information_schema", "performance_schema", "db_infobase"}

const (
	// SpiderScheduleWaitTimeout TODO
	SpiderScheduleWaitTimeout = 48 * time.Hour
	// SpiderRemoveOldTaskBeforeDays 不少于 14 day
	SpiderRemoveOldTaskBeforeDays = 30
	// SpiderTaskMaxRunHours TODO
	SpiderTaskMaxRunHours = 48
)

// SpiderNodeShardValue spider 全局备份，对 spider 节点备份假设的 shard_value 值
// 比如 为 0，则 spider node 备份任务会写到 spt0 节点，spider node备份任务查询spider表时，实际是从 spt0 获取的
// 注意不能指定负数，因为 -1 mod 2 的结果也为负数，会无法写入数据
const SpiderNodeShardValue = 0

// SkipMyisamTableMaxValue 大于该值，不检查 myisam 数量
const SkipMyisamTableMaxValue = 99999

// ZstdSuffix zstd compress file suffix
const ZstdSuffix = ".zst"
const QpSuffix = ".qp"

const (
	MydumperTimeLayout   = "2006-01-02 15:04:05"
	XtrabackupTimeLayout = "2006-01-02 15:04:05"
)

const (
	// FileSchema TODO
	FileSchema = "schema"
	// FileData TODO
	FileData = "data"
	// FileMetadata TODO
	FileMetadata = "metadata"
	// FileOther TODO
	FileOther = "other"
	// FilePriv TODO
	FilePriv = "priv"
	// FilePart tar part
	FilePart = "part"
	FileTar  = "tar"
	// FileDirectory 未打包的目录
	FileDirectory = "dir"
	FileIndex     = "index"

	SuffixIndex = ".index"
	SuffixPriv  = ".priv"
	SuffixTar   = ".tar"
)

const DBAReportBase = "/home/mysql/dbareport"

const DbbackupGoInstallPath = "/home/mysql/dbbackup-go"

const MysqlCrondUrl = "http://127.0.0.1:9999"

const MysqlRotateBinlogInstallPath = "/home/mysql/mysql-rotatebinlog"

const (
	ToolMydumper         = "mydumper"
	ToolMysqldump        = "mysqldump"
	ToolXtrabackup       = "xtrabackup"
	ToolTmysqldump       = "tmysqldump"
	ToolMyrocksHotbackup = "myrocks_hotbackup"
	ToolTokudbBackup     = "tokudb_back.pl"
)

// KillDelayMilliSec 中断信号延迟毫秒数
const KillDelayMilliSec = 100

// BackupInterruptWaitSec 备份超时后发出中断信号，等待备份命令退出(恢复 slave 复制状态)的最长秒数
const BackupInterruptWaitSec = 30

const LocalRemoved = "local_removed"
