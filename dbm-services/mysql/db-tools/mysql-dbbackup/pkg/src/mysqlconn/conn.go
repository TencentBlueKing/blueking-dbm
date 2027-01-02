// Package mysqlconn TODO
package mysqlconn

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/pkg/errors"
	"github.com/samber/lo"
	"github.com/spf13/cast"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/util"

	// mysql driver
	_ "github.com/go-sql-driver/mysql"
)

// InitConn create mysql connection
func InitConn(cfg *config.Public) (*sql.DB, error) {
	dsn := fmt.Sprintf("%s:%s@tcp(%s:%d)/?parseTime=%t&loc=Local",
		cfg.MysqlUser, cfg.MysqlPasswd, cfg.MysqlHost, cfg.MysqlPort, true)
	db, err := sql.Open("mysql", dsn)
	if err != nil {
		logger.Log.Error("can't create the connection to Mysql server:", err)
		return nil, err
	}
	if err := db.Ping(); err != nil {
		logger.Log.Error("The connection is dead:", err)
		return nil, err
	}
	return db, nil
}

// InitConnx create mysql connection of sqlx
func InitConnx(cfg *config.Public, ctx context.Context) (*sqlx.DB, error) {
	if db, err := InitConn(cfg); err != nil {
		return nil, err
	} else {
		return sqlx.NewDb(db, "mysql"), nil
	}
}

// GetSingleGlobalVar get single global variable
// 兼容 8.4 去除了 slave/master 关键字
func GetSingleGlobalVar(variableName string, dbh *sql.DB, serverVersion string) (val string, err error) {
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		variableName = strings.ReplaceAll(variableName, "slave_", "replica_")
		variableName = strings.ReplaceAll(variableName, "master_", "source_")
	}
	var varName, varValue string
	sqlStr := fmt.Sprintf("show global variables like '%s'", variableName)
	row := dbh.QueryRow(sqlStr)
	if err = row.Scan(&varName, &varValue); err != nil {
		return "", err
	}
	return varValue, nil
}

// GetGlobalVars 一次查询多个全局变量: show global variables where Variable_name in (...)，各版本都支持
// 按 serverVersion 把 slave_/replica_、master_/source_ 换成该版本实际的变量名再查询(见 globalVarNameByVersion)，
// 返回 map 的 key 用调用方传入的名字。不存在的变量不会出现在返回的 map 里
func GetGlobalVars(variableNames []string, dbh *sql.DB, serverVersion string) (map[string]string, error) {
	vars := make(map[string]string, len(variableNames))
	if len(variableNames) == 0 {
		return vars, nil
	}
	// 实际查询名(小写) -> 传入名字
	queryNames := make(map[string]string, len(variableNames))
	quoted := make([]string, 0, len(variableNames))
	for _, name := range variableNames {
		qName := globalVarNameByVersion(name, serverVersion)
		queryNames[strings.ToLower(qName)] = name
		quoted = append(quoted, fmt.Sprintf("'%s'", strings.ReplaceAll(qName, "'", "")))
	}
	sqlStr := fmt.Sprintf("show global variables where Variable_name in (%s)", strings.Join(quoted, ","))
	rows, err := dbh.Query(sqlStr)
	if err != nil {
		return nil, errors.WithMessage(err, sqlStr)
	}
	defer rows.Close()
	for rows.Next() {
		var varName, varValue string
		if err = rows.Scan(&varName, &varValue); err != nil {
			return nil, errors.WithMessage(err, sqlStr)
		}
		if name, ok := queryNames[strings.ToLower(varName)]; ok {
			vars[name] = varValue
		}
	}
	if err = rows.Err(); err != nil {
		return nil, errors.WithMessage(err, sqlStr)
	}
	return vars, nil
}

// globalVarNameByVersion 返回变量在 serverVersion 下实际的名字(只处理前缀):
//
//	>= 8.4.0: 只有新名字，slave_ -> replica_, master_ -> source_
//	< 8.0.26: 只有老名字，replica_ -> slave_, source_ -> master_ (如 replica_parallel_type 在 8.0.26 之前叫 slave_parallel_type)
//	8.0.26 ~ 8.3: 新老名字同时存在，用传入的名字
func globalVarNameByVersion(name string, serverVersion string) string {
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		switch {
		case strings.HasPrefix(name, "slave_"):
			return "replica_" + strings.TrimPrefix(name, "slave_")
		case strings.HasPrefix(name, "master_"):
			return "source_" + strings.TrimPrefix(name, "master_")
		}
	} else if util.MysqlVersionCompare(serverVersion, "8.0.26") < 0 {
		switch {
		case strings.HasPrefix(name, "replica_"):
			return "slave_" + strings.TrimPrefix(name, "replica_")
		case strings.HasPrefix(name, "source_"):
			return "master_" + strings.TrimPrefix(name, "source_")
		}
	}
	return name
}

// SetGlobalVarAndReturnOrigin set global and return origin value
func SetGlobalVarAndReturnOrigin(variableName, varValue string, dbh *sql.DB, serverVersion string) (originVal string, err error) {
	originValue, err := GetSingleGlobalVar(variableName, dbh, serverVersion)
	if err != nil {
		return "", err
	}
	err = SetSingleGlobalVar(variableName, varValue, dbh, serverVersion)
	return originValue, err
}

// SetSingleGlobalVar set global
// 兼容 8.4 去除了 slave/master 关键字
func SetSingleGlobalVar(varName, varValue string, dbh *sql.DB, serverVersion string) error {
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		varName = strings.ReplaceAll(varName, "slave_", "replica_")
		varName = strings.ReplaceAll(varName, "master_", "source_")
	}
	var sqlStr = ""
	if _, e := cmutil.ToBoolExtE(varValue); e == nil {
		sqlStr = fmt.Sprintf("SET GLOBAL %s=%s", varName, varValue)
	} else if _, e := cast.ToFloat64E(varValue); e == nil { // fix Incorrect argument type to variable
		sqlStr = fmt.Sprintf("SET GLOBAL %s=%s", varName, varValue)
	} else {
		sqlStr = fmt.Sprintf("SET GLOBAL %s='%s'", varName, varValue)
	}
	if _, err := dbh.Exec(sqlStr); err != nil {
		return err
	}
	return nil
}

// MysqlSingleColumnQuery Send query to mysql, and query result should contain only one column
func MysqlSingleColumnQuery(queryStr string, dbh *sql.DB) ([]string, error) {
	var resArray []string
	var res string
	rows, err := dbh.Query(queryStr)
	if err != nil {
		logger.Log.Error("can't send query to Mysql server , error :", err)
		return resArray, err
	}
	defer rows.Close()
	for rows.Next() {
		err := rows.Scan(&res)
		if err != nil {
			logger.Log.Error("can't scan query result, error :", err)
			return resArray, err
		}
		resArray = append(resArray, res)
	}
	return resArray, nil
}

// GetMysqlVersion Get the server version of mysql
func GetMysqlVersion(dbh *sql.DB) (string, error) {
	version, err := MysqlSingleColumnQuery("select version()", dbh)
	if err != nil {
		logger.Log.Error("can't select mysql version , error :", err)
		return "", err
	}
	return version[0], nil
}

func GetBinlogFormat(dbh *sql.DB, serverVersion string) (string, string) {
	binlogEnabled, _ := GetSingleGlobalVar("log_bin", dbh, serverVersion)
	if cmutil.ToBoolExt(binlogEnabled) {
		binlogFormat, _ := GetSingleGlobalVar("binlog_format", dbh, serverVersion)
		binlogRowImage, _ := GetSingleGlobalVar("binlog_row_image", dbh, serverVersion)
		return binlogFormat, binlogRowImage
	}
	return "", ""
}

// GetStorageEngine Get the storage engine from mysql server, to lower
func GetStorageEngine(dbh *sql.DB) (string, error) {
	version, err := MysqlSingleColumnQuery("select @@default_storage_engine", dbh)
	if err != nil {
		logger.Log.Error("can't get default storage_engine, error :", err)
		return "", err
	}

	return strings.ToLower(version[0]), nil
}

// GetProcesslist get processlist
func GetProcesslist(ctx context.Context, db *sql.DB) ([]native.SelectProcessListResp, error) {
	dbw := native.DbWorker{Db: db}
	return dbw.SelectLongRunningProcesslist(1)
}

// GetDataDir get datadir from mysql server
// if failed, try to get datadir from my.cnf -- todo not implemented
func GetDataDir(dbh *sql.DB, myCnfPath string) (string, error) {
	dataDir, err := MysqlSingleColumnQuery("select @@datadir", dbh)
	if err != nil {
		logger.Log.Error("can't select @@datadir, error :", err)
		return "", err
	}
	return dataDir[0], nil
}

// GetDatabases show databases like
// like == ” means all
func GetDatabases(like string, dbh *sql.DB) ([]string, error) {
	sqlStr := fmt.Sprintf("show databases like %s", mysqlcomm.UnsafeEqual(like, "'"))
	if like == "" {
		sqlStr = "show databases"
	}
	databases, err := MysqlSingleColumnQuery(sqlStr, dbh)
	return databases, err
}

// HasTriggersInDb 判断指定库是否存在触发器
// mydumper/mysqldump 带 --triggers 时会对每个表检查触发器，没有触发器时没必要带上该参数
// 按库执行 SHOW TRIGGERS：5.7 的 information_schema.TRIGGERS 不带库条件会打开实例上所有表
// 查询异常时返回 err，由调用方保守处理
func HasTriggersInDb(db *sql.DB, database string) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	rows, err := db.QueryContext(ctx, "SHOW TRIGGERS FROM `"+strings.ReplaceAll(database, "`", "``")+"`")
	if err != nil {
		return false, errors.WithMessagef(err, "SHOW TRIGGERS FROM %s", database)
	}
	defer rows.Close()
	hasTriggers := rows.Next()
	return hasTriggers, rows.Err()
}

// TestEngineTablesNum 判断指定的标引擎数量，是否超过允许值
// 注意，这里是为了避免 count information_schema.tables 全表，导致打开所有表
// 比如 MyISAM, 10, 返回 true 表示 myisam 表的数量超过 10个，false表示少于 10个
// 已经剔除系统库。 greaterThenNum >= (99999) cst.SkipMyisamTableMaxValue 表示不检查
func TestEngineTablesNum(engine string, greaterThenNum int, dbh *sql.DB) (bool, error) {
	if greaterThenNum >= cst.SkipMyisamTableMaxValue {
		return false, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	sqlStr := fmt.Sprintf(
		`SELECT table_schema, table_name FROM information_schema.tables `+
			`WHERE table_schema not in (%s) AND engine = %s AND TABLE_TYPE ='BASE TABLE' LIMIT %d`,
		mysqlcomm.UnsafeIn(native.DBSys, "'"), mysqlcomm.UnsafeEqual(engine, "'"), greaterThenNum+1,
	)
	if res, err := dbh.QueryContext(ctx, sqlStr); err != nil {
		return false, errors.WithMessage(err, "test engine tables count")
	} else {
		defer res.Close()
		rowsCount := 0
		for res.Next() {
			rowsCount += 1
		}
		if rowsCount > greaterThenNum {
			return true, nil
		}
		return false, nil
	}
}

// GetAllMysqlCharset Get charset of mysql server
func GetAllMysqlCharset(server, db, table, column bool, dbh *sql.DB) ([]string, error) {
	var mysqlCharsets []string
	notInClause, _ := mysqlcomm.UnsafeBuilderStringIn(cst.SysDbsExcludeForFull, "'")

	// server charset
	if server {
		serverCharset, err := MysqlSingleColumnQuery("select @@character_set_server", dbh)
		if err != nil {
			logger.Log.Error("can't select mysql server charset , error :", err)
			return mysqlCharsets, err
		}
		mysqlCharsets = append(mysqlCharsets, serverCharset...)
	}

	// column charset
	if column {
		columnCharset, err := MysqlSingleColumnQuery(
			fmt.Sprintf("select distinct CHARACTER_SET_NAME from information_schema.COLUMNS "+
				"where CHARACTER_SET_NAME is not null and  table_schema not in (%s)", notInClause), dbh)
		if err != nil {
			logger.Log.Error("can't select mysql column charset , error :", err)
			return mysqlCharsets, err
		}
		mysqlCharsets = append(mysqlCharsets, columnCharset...)
	}

	// table charset
	if table {
		// join with information_schema.COLLATION_CHARACTER_SET_APPLICABILITY to fetch table charset is too heavy
		tableCharset, err := MysqlSingleColumnQuery(
			fmt.Sprintf("select distinct TABLE_COLLATION from information_schema.tables "+
				"where TABLE_COLLATION is not null and table_schema not in (%s)", notInClause), dbh)
		if err != nil {
			logger.Log.Error("can't select mysql table charset , error :", err)
			return mysqlCharsets, err
		}
		// utf8mb4_general_ci to utf8mb4
		tableCharset = lo.Uniq(lo.Map(tableCharset, func(item string, _ int) string {
			return strings.Split(item, "_")[0]
		}))
		mysqlCharsets = append(mysqlCharsets, tableCharset...)
	}

	// database charset
	if db {
		databaseCharset, err := MysqlSingleColumnQuery(
			fmt.Sprintf("select distinct DEFAULT_CHARACTER_SET_NAME from information_schema.SCHEMATA "+
				"where DEFAULT_CHARACTER_SET_NAME is not null and schema_name not in (%s)", notInClause), dbh)
		if err != nil {
			logger.Log.Error("can't select mysql database charset , error :", err)
			return mysqlCharsets, err
		}
		mysqlCharsets = append(mysqlCharsets, databaseCharset...)
	}
	return lo.Uniq(mysqlCharsets), nil
}

// ShowMysqlSlaveStatus Show the slave status of mysql server
// if server is master, return local ip:port
// if there is no output, return err
func ShowMysqlSlaveStatus(db *sql.DB, serverVersion string) (result *mysqlcomm.SlaveStatus, err error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	result = &mysqlcomm.SlaveStatus{}
	dbx := sqlx.NewDb(db, "mysql")

	sqlStr := "show slave status /* from dbbackup */"
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	if err := dbx.Unsafe().GetContext(ctx, result, sqlStr); err != nil {
		// empty will return error
		return nil, errors.WithMessage(err, "show slave status")
	}
	result.ReplicaToSlave() // 兼容 8.4 的 slave -> replica
	if result.MasterHost == "" {
		// 返回 nil
		return nil, errors.New("this is master")
	}
	return
}

func GetSlaveStatusMasterInfo(db *sql.DB, serverVersion string) (masterHost string, masterPort int, err error) {
	slaveStatus, err := ShowMysqlSlaveStatus(db, serverVersion)
	if err != nil {
		return "", 0, err
	}
	return slaveStatus.MasterHost, slaveStatus.MasterPort, nil
}

type ShowMasterStatus struct {
	File            string `db:"File"`
	Position        int64  `db:"Position"`
	ExecutedGtidSet string `db:"Executed_Gtid_Set"`
	BinlogDoDB      string `db:"Binlog_Do_DB"`
	BinlogIgnoreDB  string `db:"Binlog_Ignore_DB"`
}

func ShowMysqlMasterStatus(ftwrl bool, db *sql.DB) (status *ShowMasterStatus, err error) {
	if ftwrl {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if _, err := db.ExecContext(ctx, "flush table with read lock"); err != nil {
			return nil, errors.WithMessage(err, "flush table to get binlog position")
		} else {
			defer func() {
				_, _ = db.ExecContext(ctx, "unlock tables", 5*time.Second)
			}()
		}
	}
	var result = ShowMasterStatus{}
	dbx := sqlx.NewDb(db, "mysql")
	if err := dbx.Get(&result, "show master status"); err != nil {
		return nil, err
	}
	return &result, nil
}

func StartSlaveThreads(ioThread, sqlThread bool, db *sql.DB, serverVersion string) error {
	sqlStr := ""
	switch {
	case ioThread && sqlThread:
		sqlStr = "START SLAVE /* from dbbackup */"
	case ioThread:
		sqlStr = "START SLAVE io_thread /* from dbbackup */"
	case sqlThread:
		sqlStr = "START SLAVE sql_thread /* from dbbackup */"
	default:
		return nil
	}
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "SLAVE", "REPLICA")
	}
	_, err := db.Exec(sqlStr)
	return err
}

// StopSlaveThreads 用法同 StartSlaveThreads
// stop slave 可能需要很久的时间，这里不设置超时(设置超时反而可能因超时失败，但实际 stop 成功)
func StopSlaveThreads(ioThread, sqlThread bool, db *sql.DB, serverVersion string) error {
	sqlStr := ""
	switch {
	case ioThread && sqlThread:
		sqlStr = "STOP SLAVE /* from dbbackup */"
	case ioThread:
		sqlStr = "STOP SLAVE io_thread /* from dbbackup */"
	case sqlThread:
		sqlStr = "STOP SLAVE sql_thread /* from dbbackup */"
	default:
		return nil
	}
	if util.MysqlVersionCompare(serverVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "SLAVE", "REPLICA")
	}
	_, err := db.Exec(sqlStr)
	return err
}

// IsSlaveSqlThreadRunning 判断 sql_thread 是否在运行
func IsSlaveSqlThreadRunning(db *sql.DB, serverVersion string) (bool, error) {
	slaveStatus, err := ShowMysqlSlaveStatus(db, serverVersion)
	if err != nil {
		return false, err
	}
	return strings.EqualFold(slaveStatus.SlaveSqlRunning, "Yes"), nil
}

// SetGlobalAndRestartSqlThread 设置全局变量，并重启 sql_thread 使其生效
// slave_parallel_workers 这类变量在 sql_thread 运行时修改不会立即生效，需要 stop/start sql_thread
// sql_thread 未运行时，只设置变量，不会去启动 sql_thread
func SetGlobalAndRestartSqlThread(varName, varValue string, db *sql.DB, serverVersion string) error {
	sqlThreadRunning, err := IsSlaveSqlThreadRunning(db, serverVersion)
	if err != nil {
		// 非 slave(没有复制关系)时 show slave status 会报错，此时直接设置变量
		logger.Log.Warnf("get slave status failed, will set %s=%s without restarting sql_thread, err: %s",
			varName, varValue, err.Error())
		return SetSingleGlobalVar(varName, varValue, db, serverVersion)
	}
	if !sqlThreadRunning {
		return SetSingleGlobalVar(varName, varValue, db, serverVersion)
	}
	if err := StopSlaveThreads(false, true, db, serverVersion); err != nil {
		return errors.WithMessage(err, "stop slave sql_thread")
	}
	logger.Log.Infof("stopped slave sql_thread to set %s=%s", varName, varValue)
	setErr := SetSingleGlobalVar(varName, varValue, db, serverVersion)
	if err := StartSlaveThreads(false, true, db, serverVersion); err != nil {
		if setErr != nil {
			return errors.WithMessagef(setErr, "set %s=%s", varName, varValue)
		}
		return errors.WithMessage(err, "start slave sql_thread")
	}
	logger.Log.Infof("started slave sql_thread after set %s=%s", varName, varValue)
	return setErr
}

// IsPrimaryCtl check tc_is_primary
func IsPrimaryCtl(dbw *DbWorker) (bool, error) {
	sqlStr := fmt.Sprintf(`tdbctl get primary`)
	var SERVER_NAME, HOST string
	var PORT, IS_THIS_SERVER int
	err := dbw.Db.QueryRow(sqlStr).Scan(&SERVER_NAME, &HOST, &PORT, &IS_THIS_SERVER)
	if err != nil {
		return false, errors.WithMessage(err, "query 'tdbctl get primary'")
	}
	if IS_THIS_SERVER == 1 {
		return true, nil
	}
	return false, nil
}

//// MysqlUptime mysql uptime in seconds
//func MysqlUptime(db *sqlx.DB) (int, error) {
//	sqlStr := fmt.Sprintf(`show global status like 'uptime'`)
//	var Variable_name string
//	var Value int
//	err := db.QueryRow(sqlStr).Scan(&Variable_name, &Value)
//	if err != nil {
//		return 0, errors.WithMessage(err, sqlStr)
//	}
//	return Value, nil
//}

// IsPrimarySpider spider is primary when tdbctl is primary
// dbw is spider inst
func IsPrimarySpider(spiderInst InsObject) (bool, error) {
	instCtl := GetTdbctlInst(spiderInst)
	dbwCtl, err := instCtl.Conn()
	if err != nil {
		return false, errors.WithMessagef(err, "connect tdbctl port %d", instCtl.Port)
	}
	defer dbwCtl.Close()
	isPrimary, err := IsPrimaryCtl(dbwCtl)
	return isPrimary, err
}

// GetTdbctlInst build tdbctl instance with spider port + 1000
func GetTdbctlInst(spiderInst InsObject) InsObject {
	ctlInst := InsObject{
		Host: spiderInst.Host,
		Port: mysqlcomm.GetTdbctlPortBySpider(spiderInst.Port),
		User: spiderInst.User,
		Pwd:  spiderInst.Pwd,
	}
	return ctlInst
}

// IsSpiderNode TODO
func IsSpiderNode(db *sql.DB) (tspider bool, tdbctl bool, err error) {
	sqlStr := "select version()"
	var serverVersion string
	if err := db.QueryRow(sqlStr).Scan(&serverVersion); err != nil {
		return false, false, err
	} else {
		if strings.Contains(serverVersion, "tspider") {
			return true, false, nil
		}
		if strings.Contains(serverVersion, "tdbctl") {
			return false, true, nil
		}
	}
	return false, false, nil
}

//// HasSpiderEngine TODO
//func HasSpiderEngine(db *sqlx.DB) (bool, error) {
//	sqlStr := "show engines"
//	type tableEngine struct {
//		engine  string
//		support string
//	}
//	var engines []*tableEngine
//	if err := db.QueryRow(sqlStr).Scan(&engines); err != nil {
//		return false, err
//	} else {
//		for _, row := range engines {
//			if row.engine == "SPIDER" && row.support == "YES" {
//				return true, nil
//			}
//		}
//	}
//	return false, nil
//}
