/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package native

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/spf13/cast"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util"
)

// DbWorker TODO
type DbWorker struct {
	Dsn string
	Db  *sql.DB
	// ServerVersion 8.4之后很多命令都需要把 slave-replica, master->source
	ServerVersion string
}

// NewDbWorker open connection add run select @@version(not ping)
// version will be used to construct custom command like slave->replica,master->source, or grant privileges...
func NewDbWorker(dsn string) (*DbWorker, error) {
	var err error
	dbw := &DbWorker{
		Dsn: dsn,
	}
	dbw.Db, err = sql.Open("mysql", dbw.Dsn)
	if err != nil {
		return nil, err
	}
	// check connect with timeout
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err = dbw.Db.QueryRowContext(ctx, "SELECT @@version").Scan(&dbw.ServerVersion); err != nil {
		return nil, err
	}
	return dbw, nil
}

// NewDbWorkerNoPing mysql-proxy supports very few queries, which do not include PINGs
// In this case, we do not ping after a connection is build,
// and let the function caller to decide if the connection is healthy
func NewDbWorkerNoPing(host, user, password string) (*DbWorker, error) {
	var err error
	dbw := &DbWorker{
		Dsn: fmt.Sprintf("%s:%s@tcp(%s)/?timeout=5s&multiStatements=true", user, password, host),
	}
	dbw.Db, err = sql.Open("mysql", dbw.Dsn)
	if err != nil {
		return nil, err
	}
	/*
		if err = dbw.Db.QueryRow("SELECT version").Scan(&dbw.ServerVersion); err != nil {
			return nil, err
		}
	*/
	return dbw, nil
}

// Stop close connection
// 允许 h 为 nil, 连接没建起来时一般是 defer 里直接调用, 不应该 panic
func (h *DbWorker) Stop() {
	h.Close()
}

// Close close connection
// 允许 h 为 nil, 连接没建起来时一般是 defer 里直接调用, 不应该 panic
func (h *DbWorker) Close() {
	if h == nil || h.Db == nil {
		return
	}
	if err := h.Db.Close(); err != nil {
		logger.Warn("close db handler failed, err:%s", err.Error())
	}
}

// Exec 执行任意sql，返回影响行数
func (h *DbWorker) Exec(query string, args ...interface{}) (int64, error) {
	ret, err := h.Db.Exec(query, args...)
	if err != nil {
		return 0, err
	}
	return ret.RowsAffected()
}

// ExecWithTimeout 执行任意sql，返回影响行数
// 超时
func (h *DbWorker) ExecWithTimeout(dura time.Duration, query string, args ...interface{}) (int64, error) {
	ctx := context.Background()
	ctx, cancel := context.WithTimeout(ctx, dura)
	defer cancel()
	ret, err := h.Db.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, err
	}
	return ret.RowsAffected()
}

// ExecMore 执行一堆sql
// 会在同一个连接里执行
// 空元素会跳过
func (h *DbWorker) ExecMore(sqls []string) (rowsAffectedCount int64, err error) {
	ctx := context.Background()
	return h.ExecMoreContext(sqls, ctx)
}

// ExecMoreContext 在同一个连接里执行多个sql
func (h *DbWorker) ExecMoreContext(sqls []string, ctx context.Context) (rowsAffected int64, err error) {
	var c int64
	db, err := h.Db.Conn(ctx)
	if err != nil {
		return 0, err
	}
	defer db.Close()
	for _, sqlStr := range sqls {
		if strings.TrimSpace(sqlStr) == "" {
			continue
		}
		ret, err := db.ExecContext(ctx, sqlStr)
		if err != nil {
			return rowsAffected, fmt.Errorf("exec %s failed,err:%w", sqlStr, err)
		}
		if c, err = ret.RowsAffected(); err != nil {
			return rowsAffected, fmt.Errorf("exec %s failed,err:%w", sqlStr, err)
		}
		rowsAffected += c
	}
	return
}

// Queryx execute query use sqlx
func (h *DbWorker) Queryx(data interface{}, query string, args ...interface{}) error {
	// logger.Info("Queryx:%s, args:%v", query, args)
	db := sqlx.NewDb(h.Db, "mysql")
	udb := db.Unsafe()
	if err := udb.Select(data, query, args...); err != nil {
		return fmt.Errorf("sqlx select failed, err:%w", err)
	}
	return nil
}

// Queryxs execute query use sqlx return Single column
func (h *DbWorker) Queryxs(data interface{}, query string) error {
	// logger.Info("Queryxs:%s", query)
	db := sqlx.NewDb(h.Db, "mysql")
	udb := db.Unsafe()
	if err := udb.Get(data, query); err != nil {
		return err
	}
	return nil
}

// Get just use sqlx get function
func (h *DbWorker) Get(data interface{}, query string, args ...interface{}) error {
	db := sqlx.NewDb(h.Db, "mysql")
	udb := db.Unsafe()
	return udb.Get(data, query, args...)
}

// QueryOneColumn query one column rows to slice
// if not row found, return error
func (h *DbWorker) QueryOneColumn(columnName string, query string) ([]string, error) {
	logger.Info("QueryOneColumn: %s, params:%v", query)
	if ret, err := h.Query(query); err != nil {
		return nil, err
	} else {
		colValues := []string{}
		if len(ret) > 0 {
			row0 := ret[0]
			if _, ok := row0[columnName]; !ok {
				return nil, fmt.Errorf("column name %s not found", columnName)
			}
		}
		for _, row := range ret {
			colValues = append(colValues, cast.ToString(row[columnName]))
		}
		return colValues, nil
	}
}

// Query conv rows list to map
// 查询结果为空时，返回 not row found
func (h *DbWorker) Query(query string) ([]map[string]interface{}, error) {
	return h.QueryWithArgs(query)
}

// QueryWithArgs conv rows list to map
// 查询结果为空时，返回 not row found
func (h *DbWorker) QueryWithArgs(query string, args ...interface{}) ([]map[string]interface{}, error) {
	// logger.Info("Query: %s, params:%v", query, args)
	var rows *sql.Rows
	var err error
	if len(args) == 0 {
		rows, err = h.Db.Query(query)
	} else {
		rows, err = h.Db.Query(query, args...)
	}
	if err != nil {
		return nil, err
	}
	defer func() {
		if errx := rows.Close(); errx != nil {
			logger.Warn("close row failed, err:%s", errx.Error())
			err = errx
		}
	}()
	// get all columns name
	columns, err := rows.Columns()
	if err != nil {
		return nil, err
	}
	values := make([]sql.RawBytes, len(columns))
	scanArgs := make([]interface{}, len(values))
	for i := range values {
		scanArgs[i] = &values[i]
	}
	result := make([]map[string]interface{}, 0)
	for rows.Next() {
		row := make(map[string]interface{})
		err = rows.Scan(scanArgs...)
		if err != nil {
			return nil, err
		}
		var value string
		for i, col := range values {
			if col == nil {
				value = "NULL"
			} else {
				value = string(col)
			}
			row[columns[i]] = value
		}
		result = append(result, row)
	}
	if err = rows.Err(); err != nil {
		return nil, err
	}
	if len(result) == 0 {
		return nil, errors.New(NotRowFound)
	}
	return result, nil
}

// QueryGlobalVariables TODO
func (h *DbWorker) QueryGlobalVariables() (map[string]string, error) {
	result := make(map[string]string)
	rows, err := h.Db.Query("SHOW GLOBAL VARIABLES")
	if err != nil {
		return result, err
	}
	defer rows.Close()
	for rows.Next() {
		var key, val string
		err := rows.Scan(&key, &val)
		if err != nil {
			continue
		}
		result[key] = val
	}
	return result, nil
}

// ExecuteAdminSql for example, flush binary logs; set global binlog_format=row;
func (h *DbWorker) ExecuteAdminSql(admSql string) error {
	_, err := h.Db.Exec(admSql)
	if err != nil {
		return err
	}
	return nil
}

// IsNotRowFound TODO
func (h *DbWorker) IsNotRowFound(err error) bool {
	return err.Error() == NotRowFound
}

// ShowSlaveStatus 返回结构化的查询show slave status
func (h *DbWorker) ShowSlaveStatus() (resp ShowSlaveStatusResp, err error) {
	sqlStr := "show slave status;"
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	err = h.Queryxs(&resp, sqlStr)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ShowSlaveStatusResp{}, nil
		}
	}
	resp.ReplicaToSlave()
	return
}

// ChangeMaster change master to or change replication source to
func (h *DbWorker) ChangeMaster(host, user, pass string, port int, file string, pos int) error {
	sqlStr := fmt.Sprintf(
		`CHANGE MASTER TO MASTER_HOST='%s', 
			MASTER_USER ='%s', 
			MASTER_PASSWORD='%s',
			MASTER_PORT=%d,
			MASTER_LOG_FILE='%s',
			MASTER_LOG_POS=%d`,
		host,
		user,
		pass,
		port,
		file,
		pos,
	)
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "MASTER", "SOURCE")
		sqlStr = strings.Replace(sqlStr, "CHANGE", "CHANGE REPLICATION", 1)
	}
	return h.ExecuteAdminSql(sqlStr)
}

// TotalDelayBinlogSize 获取Slave 延迟的总binlog size,total 单位byte
func (h *DbWorker) TotalDelayBinlogSize() (total int, err error) {
	maxbinlogsize_str, err := h.GetSingleGlobalVar("max_binlog_size")
	if err != nil {
		return -1, err
	}
	maxbinlogsize, err := strconv.Atoi(maxbinlogsize_str)
	if err != nil {
		return -1, err
	}
	ss, err := h.ShowSlaveStatus()
	if err != nil {
		logger.Error("show slave status failed %s", err.Error())
		return -1, err
	}
	masterBinIdx, err := getIndexFromBinlogFile(ss.MasterLogFile)
	if err != nil {
		return -1, err
	}
	relayBinIdx, err := getIndexFromBinlogFile(ss.RelayMasterLogFile)
	if err != nil {
		return -1, err
	}
	return (masterBinIdx-relayBinIdx)*maxbinlogsize - ss.ExecMasterLogPos + ss.ReadMasterLogPos, nil
}

// getIndexFromBinlogFile TODO
// eg：fileName binlog20000.224712
// output: 224712
func getIndexFromBinlogFile(fileName string) (seq int, err error) {
	ss := strings.Split(fileName, ".")
	if len(ss) == 0 {
		return -1, fmt.Errorf("empty after split . %s", fileName)
	}
	return strconv.Atoi(ss[1])
}

// ShowMasterStatus 返回结构化的查询show slave status
func (h *DbWorker) ShowMasterStatus() (resp MasterStatusResp, err error) {
	return h.ShowMasterStatusContext(context.Background())
}

// ShowMasterStatusContext 同 ShowMasterStatus，支持 ctx 超时 / 取消；无结果时返回空结构且 err 为 nil
func (h *DbWorker) ShowMasterStatusContext(ctx context.Context) (resp MasterStatusResp, err error) {
	sqlStr := "show master status;"
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		// show master status: is no longer support
		sqlStr = "SHOW BINARY LOG STATUS;"
	}
	err = sqlx.NewDb(h.Db, "mysql").Unsafe().GetContext(ctx, &resp, sqlStr)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return MasterStatusResp{}, nil
		}
	}
	return
}

// ShowSlaveHosts 返回结构化的查询show slave hosts
func (h *DbWorker) ShowSlaveHosts() (resp []SlaveHostResp, err error) {
	err = h.Queryx(&resp, "show slave hosts;")
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return []SlaveHostResp{}, nil
		}
	}
	return
}

// SelectVersion 查询version
func (h *DbWorker) SelectVersion() (version string, err error) {
	err = h.Queryxs(&version, "select version() as version;")
	return
}

// IsEnableGtid just enable gtid
func (h *DbWorker) IsEnableGtid() (enables bool, err error) {
	val, err := h.GetSingleGlobalVar("gtid_mode")
	if err != nil {
		return false, err
	}
	return strings.ToUpper(strings.TrimSpace(val)) == "ON", err
}

// HasTokudb 判断是否安装tokudb引擎
func (h *DbWorker) HasTokudb() (has bool, err error) {
	var engine string
	err = h.Queryxs(&engine, "select engine from information_schema.engines where engine='tokudb';")
	if err == sql.ErrNoRows {
		return false, nil
	}
	return cmutil.IsNotEmpty(engine), err
}

// SelectNow 获取实例的当前时间。不是获取机器的，因为可能存在时区不一样
func (h *DbWorker) SelectNow() (nowTime string, err error) {
	err = h.Queryxs(&nowTime, "select now() as now_time;")
	return
}

// GetBinlogDir 获取实例的 binlog_dir 和 binlog file prefix
// 从 mysqld 在线变量里获取失败，则从 my.cnf 里获取
func (h *DbWorker) GetBinlogDir(port int) (string, string, error) {
	cnfFile := util.CnfFile{}
	if logBinBasename, err := h.GetSingleGlobalVar("log_bin_basename"); err == nil {
		if logBinBasename != "" {
			binlogDir, namePrefix, err2 := cnfFile.ParseLogBinBasename(logBinBasename)
			if err2 == nil {
				return binlogDir, namePrefix, nil
			}
		}
	} else {
		logger.Warn("failed to get global variables log_bin_basename: %s", err.Error())
	}
	cnfFile.FileName = util.GetMyCnfFileName(port)
	if err := cnfFile.Load(); err != nil {
		return "", "", err
	} else {
		return cnfFile.GetBinLogDir()
	}
}

// GetSocketPath get socket path
func (h *DbWorker) GetSocketPath() (string, error) {
	socketPath, err := h.GetSingleGlobalVar("socket")
	if err != nil {
		return "", err
	}
	return socketPath, nil
}

// ShowApplicationProcesslist 查询是否存在非系统用户的processlist
// 已经忽略了dbsysUsers
func (h *DbWorker) ShowApplicationProcesslist(sysUsers []string) (processLists []SelectProcessListResp, err error) {
	users := slices.Concat(sysUsers, dbSysUsers)
	query, args, err := sqlx.In("select * from information_schema.processlist  where  User not in (?)", users)
	if err != nil {
		return nil, err
	}
	err = h.Queryx(&processLists, query, args...)
	return processLists, err
}

// SelectProcesslist TODO
func (h *DbWorker) SelectProcesslist(usersIn []string) (processList []SelectProcessListResp, err error) {
	query, args, err := sqlx.In("select * from information_schema.processlist where User in (?);", usersIn)
	if err != nil {
		return nil, err
	}
	if err := h.Queryx(&processList, query, args...); err != nil {
		return nil, err
	}
	return processList, nil
}

// SelectLongRunningProcesslist 查询Time > ? And state != 'Sleep'的processLists
func (h *DbWorker) SelectLongRunningProcesslist(time int) ([]SelectProcessListResp, error) {
	var userExcluded = []string{"repl", "system user", "event_scheduler"}
	var processList []SelectProcessListResp
	query, args, err := sqlx.In(
		"select * from information_schema.processlist where  Command <> 'Sleep' and Time > ? and User Not In (?)",
		time, userExcluded,
	)
	if err != nil {
		return nil, err
	}
	if err := h.Queryx(&processList, query, args...); err != nil {
		return nil, err
	}
	return processList, nil
}

// ShowOpenTables TODO
/*
ShowOpenTables
   show open tables;
   +---------------+---------------------------------------+--------+-------------+
   | Database      | Table                                 | In_use | Name_locked |
   +---------------+---------------------------------------+--------+-------------+
   | dbPrdsDevBak  | tb_app_max_bak                        |      0 |           0 |
*/
// 查询实例上被打开的表
// 忽略系统库
func (h *DbWorker) ShowOpenTables(sleepTime time.Duration) (openTables []ShowOpenTablesResp, err error) {
	if _, err = h.ExecWithTimeout(time.Second*5, "flush tables;"); err != nil {
		return nil, err
	}
	// wait a moment before check opened tables
	time.Sleep(sleepTime)
	db := sqlx.NewDb(h.Db, "mysql")
	udb := db.Unsafe()
	// show open tables WHERE `Database` not in
	inStr, _ := mysqlcomm.UnsafeBuilderStringIn(DBSys, "'")
	sqlStr := fmt.Sprintf("show open tables where `Database` not in (%s)", inStr)
	if err := udb.Select(&openTables, sqlStr); err != nil {
		return nil, err
	}
	return openTables, nil
}

// GetSqlxDb get sqlx db
func (h *DbWorker) GetSqlxDb() *sqlx.DB {
	return sqlx.NewDb(h.Db, "mysql")
}

// ShowServerCharset 查询version
func (h *DbWorker) ShowServerCharset() (charset string, err error) {
	return h.GetSingleGlobalVar("character_set_server")
}

// ShowSocket  获取当前实例的socket Value
//
//	@receiver h
//	@return socket
//	@return err
func (h *DbWorker) ShowSocket() (socket string, err error) {
	return h.GetSingleGlobalVar("socket")
}

// GetSingleGlobalVar get single global variable
// 兼容 8.4 去除了 slave 关键字
func (h *DbWorker) GetSingleGlobalVar(varName string) (val string, err error) {
	var item MySQLGlobalVariableItem
	sqlstr := fmt.Sprintf("show global variables like '%s'", varName)
	if err = h.Queryxs(&item, sqlstr); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			if strings.Contains(varName, "slave_") || strings.Contains(varName, "master_") {
				varName = strings.ReplaceAll(varName, "slave_", "replica_")
				varName = strings.ReplaceAll(varName, "master_", "source_")
				return h.GetSingleGlobalVar(varName)
			}
			return "", err
		}
		return "", err
	}
	return item.Value, nil
}

// SetSingleGlobalVarAndReturnOrigin set global and return origin value
func (h *DbWorker) SetSingleGlobalVarAndReturnOrigin(varName, varValue string) (val string, err error) {
	originValue, err := h.GetSingleGlobalVar(varName)
	if err != nil {
		return "", err
	}
	if err = h.SetSingleGlobalVar(varName, varValue); err != nil {
		return "", err
	}
	return originValue, nil
}

// SetSingleGlobalVar set global, 会自动识别数字/bool/string
// 已兼容 8.4 的 slave -> replica
func (h *DbWorker) SetSingleGlobalVar(varName, varValue string) error {
	var setSqlStr string
	if valLower := strings.ToLower(varValue); slices.Contains([]string{"on", "off"}, valLower) {
		setSqlStr = fmt.Sprintf("SET GLOBAL %s=%s", varName, valLower)
	} else if varInt, err := cast.ToInt64E(varValue); err == nil {
		setSqlStr = fmt.Sprintf("SET GLOBAL %s=%d", varName, varInt)
	} else {
		setSqlStr = fmt.Sprintf("SET GLOBAL %s='%s'", varName, varValue)
	}
	logger.Info("setSqlStr: %s, varValue: %s", setSqlStr, varValue)
	if err := h.ExecuteAdminSql(setSqlStr); err != nil {
		if strings.Contains(strings.ToLower(err.Error()), "error 1193 ") {
			// ERROR 1193 (HY000): Unknown system variable 'xxx'
			if strings.Contains(varName, "slave_") || strings.Contains(varName, "master_") {
				varName = strings.ReplaceAll(varName, "slave_", "replica_")
				varName = strings.ReplaceAll(varName, "master_", "source_")
				return h.SetSingleGlobalVar(varName, varValue)
			}
			return err
		}
		return err
	}
	return nil
}

// DropUserIfExists Drop User
func DropUserIfExists(user, host string, conn *sql.Conn) error {
	ctx := context.Background()
	sqlstr := fmt.Sprintf("SELECT `Host`,`User` from `mysql`.`user` where `User`='%s' and `Host`='%s';", user, host)
	row := conn.QueryRowContext(ctx, sqlstr)
	if err := row.Scan(&host, &user); err == sql.ErrNoRows {
		// 用户不存在
		return nil
	} else {
		// 用户存在，也用幂等形式
		if _, err = conn.ExecContext(ctx, fmt.Sprintf("DROP USER /*!50706 IF EXISTS */ `%s`@`%s`;",
			user, host)); err != nil {
			return err
		}
	}
	return nil
}

// CreateUserIfNotExists Create User
// 如果用户不存在，则创建; 如果用户存在会保留之前的用户，不会修改它的密码
// 密码插件是否是 native_password 取决于 db 默认配置
func CreateUserIfNotExists(user, host, pass string, conn *sql.Conn) error {
	ctx := context.Background()
	sqlstr := fmt.Sprintf("SELECT `Host`,`User` from `mysql`.`user` where `User`='%s' and `Host`='%s';", user, host)
	row := conn.QueryRowContext(ctx, sqlstr)
	if err := row.Scan(&host, &user); err == sql.ErrNoRows {
		// 用户不存在
		createUser := fmt.Sprintf("CREATE USER /*!50706 IF NOT EXISTS */ `%s`@`%s` IDENTIFIED BY '%s'",
			user, host, pass)
		if _, err = conn.ExecContext(ctx, createUser); err != nil {
			return err
		}
	} else {
		// 用户存在，保留之前的用户
		return nil
	}
	return nil
}

// ShowDatabases 执行show database 获取所有的dbName
//
//	@receiver h
//	@return databases
//	@return err
func (h *DbWorker) ShowDatabases() (databases []string, err error) {
	err = h.Queryx(&databases, "show databases")
	return
}

// SelectDatabases 查询 databases
func (h *DbWorker) SelectDatabases(dbNameLike string) (databases []string, err error) {
	inStr, _ := mysqlcomm.UnsafeBuilderStringIn(DBSys, "'")
	dbsSql := fmt.Sprintf("select SCHEMA_NAME from information_schema.SCHEMATA where SCHEMA_NAME not in (%s) "+
		" and SCHEMA_NAME != '__cdb_recycle_bin__'", inStr)
	if dbNameLike != "" {
		dbsSql += fmt.Sprintf(" and SCHEMA_NAME like '%s'", dbNameLike)
	}
	if databases, err = h.QueryOneColumn("SCHEMA_NAME", dbsSql); err != nil {
		if h.IsNotRowFound(err) {
			return nil, nil
		}
		return nil, err
	}
	return databases, nil
}

// TableColumnDef TODO
type TableColumnDef struct {
	ColName string
	ColPos  int // int?
	ColType string
	// IntUnsigned show it signed or unsigned if ColType is int/tinyint,
	IntUnsigned bool
}

// TableColumnInfo TODO
type TableColumnInfo map[string]TableColumnDef

// TableSchema TODO
type TableSchema struct {
	DbName          string
	TableName       string
	DbTableFullname string // dbX.tableY
	SchemaStr       string

	PrimaryKey []string
	UniqueKey  []string
	ColumnMap  TableColumnInfo
}

// SelectTables 查询 tables
// db=[db1,db2] tb=[tbl1,tbl2,tbl3]
// 从上面松散的信息中，获取真实的db.table，可能最终得到 db1.tbl1 db2.tbl2 db2.tbl3
func (h *DbWorker) SelectTables(dbNames, tbNames []string) (map[string]TableSchema, error) {
	queryStr :=
		"SELECT TABLE_SCHEMA,TABLE_NAME,TABLE_TYPE,TABLE_ROWS FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' "
	if len(dbNames) > 0 {
		if dbs, err := mysqlcomm.UnsafeBuilderStringIn(dbNames, "'"); err != nil {
			return nil, err
		} else {
			queryStr += fmt.Sprintf(" AND TABLE_SCHEMA IN (%s)", dbs)
		}
	}
	if len(tbNames) > 0 {
		if tbs, err := mysqlcomm.UnsafeBuilderStringIn(tbNames, "'"); err != nil {
			return nil, err
		} else {
			queryStr += fmt.Sprintf(" AND TABLE_NAME IN (%s)", tbs)
		}
	}

	result, err := h.Query(queryStr)
	if err != nil {
		return nil, err
	}
	tblSchemas := make(map[string]TableSchema)

	if len(result) > 0 {
		for _, row := range result {
			dbtbl := fmt.Sprintf(`%s.%s`, row["TABLE_SCHEMA"].(string), row["TABLE_NAME"].(string))
			tblSchemas[dbtbl] = TableSchema{
				DbName:          row["TABLE_SCHEMA"].(string),
				TableName:       row["TABLE_NAME"].(string),
				DbTableFullname: dbtbl,
			}
		}

		return tblSchemas, nil
	}
	return nil, errors.New("table not found")
}

// ShowTables  获取指定库名下的所有表名
//
//	@receiver h
//	@receiver db
//	@return tables
//	@return err
func (h *DbWorker) ShowTables(db string) (tables []string, err error) {
	results, err := h.Query(fmt.Sprintf("show full tables from `%s`;", db))
	if err != nil {
		return
	}
	for _, row := range results {
		tableType, ok := row[TableType].(string)
		if !ok {
			return nil, fmt.Errorf("隐式转换失败%s", row[tableType])
		}
		// 仅仅获取表，忽略视图等
		if tableType != "BASE TABLE" {
			continue
		}
		dbCol := TablesInPrefix + db
		dbData, ok := row[dbCol].(string)
		if !ok {
			return nil, errors.New("GetTables:change result(dbData) to string fail")
		}
		tables = append(tables, dbData)
	}
	return tables, nil
}

// View view
type View struct {
	DbName  string `db:"TABLE_SCHEMA"`
	Name    string `db:"TABLE_NAME"`
	Definer string `db:"DEFINER"`
}

// GetAllViews get all views
func (h *DbWorker) GetAllViews() (views []View, err error) {
	if err = h.Queryx(&views, "select TABLE_SCHEMA,TABLE_NAME,DEFINER from information_schema.views"); err != nil {
		return
	}
	return views, nil
}

// ShowEngines 返回执行 show engines;
//
//	@receiver h
//	@return engines
//	@return err
func (h *DbWorker) ShowEngines() (engines []ShowEnginesResp, err error) {
	err = h.Queryx(&engines, "show engines")
	return
}

// IsSupportTokudb 判断实例是否开启了Tokudb引擎
//
//	@receiver h
//	@return support
//	@return err
func (h *DbWorker) IsSupportTokudb() (support bool, err error) {
	engines, err := h.ShowEngines()
	if err != nil {
		return false, err
	}
	for _, engine := range engines {
		if engine.Engine == strings.ToUpper("Tokudb") && engine.Support != "NO" {
			return true, nil
		}
	}
	return false, nil
}

// IsEmptyInstance  判断实例是否是空实例 ps:过滤系统后
//
//	@receiver h
//	@return bool
func (h *DbWorker) IsEmptyInstance() bool {
	dbs, err := h.ShowDatabases()
	if err != nil {
		return false
	}
	return isEmptyDB(dbs)
}

// GetUserHosts  获取MySQL 实例上的user,host
//
//	@receiver h
//	@return users
//	@return err
func (h *DbWorker) GetUserHosts() (users []UserHosts, err error) {
	err = h.Queryx(&users, "select user,host from mysql.user")
	return
}

// GetIsOldPasswordUsers TODO
func (h *DbWorker) GetIsOldPasswordUsers(upgradeUsers []string) (users []UserHosts, err error) {
	q, args, err := sqlx.In(`select User,
    Host,
    Password
from mysql.user
where (
        (
            plugin = ''
            AND LENGTH(Password) = 16
        )
        or plugin = 'mysql_old_password'
    )
    and User in (?)`, upgradeUsers)
	if err != nil {
		return nil, err
	}
	err = h.Queryx(&users, q, args...)
	return users, err
}

// ShowPrivForUser 获取create user &&  grant user 语句
//
//	@receiver h
//	@receiver created  5.7 以上的版本需要show create user
//	@receiver userhost
//	@return grants
//	@return err
func (h *DbWorker) ShowPrivForUser(created bool, userhost string) (grants []string, err error) {
	if created {
		var createUserSQL string
		if err = h.Queryxs(&createUserSQL, fmt.Sprintf("show create user %s", userhost)); err != nil {
			return
		}
		grants = append(grants, createUserSQL)
	}
	var grantsSQL []string
	if err = h.Queryx(&grantsSQL, fmt.Sprintf("show grants for %s", userhost)); err != nil {
		return
	}
	grants = append(grants, grantsSQL...)
	return
}

// CheckSlaveReplStatus 检查指定从库的复制线程状态与延迟是否正常（最多重试 10 次）
// slaveAddr 为被检查的从库地址（如 ip:port），用于错误与重试日志定位具体实例
func (h *DbWorker) CheckSlaveReplStatus(
	slaveAddr string,
	fn func() (resp ShowSlaveStatusResp, err error),
) (err error) {
	prefix := ""
	if slaveAddr != "" {
		prefix = fmt.Sprintf("[%s] ", slaveAddr)
	}
	return util.Retry(
		util.RetryConfig{Times: 10, DelayTime: 1},
		func() error {
			ss, err := fn()
			if err != nil {
				return fmt.Errorf("%s%w", prefix, err)
			}
			if !ss.ReplSyncIsOk() {
				return fmt.Errorf("%s主从同步状态异常,IoThread:%s,SqlThread:%s", prefix, ss.SlaveIORunning, ss.SlaveSQLRunning)
			}
			if !ss.SecondsBehindMaster.Valid {
				return fmt.Errorf("%sSecondsBehindMaster Val Is Null", prefix)
			}
			if ss.SecondsBehindMaster.Int64 > 10 {
				return fmt.Errorf("%sSecondsBehindMaster Great Than 10 Sec", prefix)
			}
			return nil
		},
	)
}

// MySQLVarsCompare MySQL 实例参数差异对比
// referInsConn 参照实例的是连接
// h 对比的实例
func (h *DbWorker) MySQLVarsCompare(referInsConn *DbWorker, checkVars []string) (err error) {
	referVars, err := referInsConn.QueryGlobalVariables()
	if err != nil {
		return err
	}
	compareVars, err := h.QueryGlobalVariables()
	if err != nil {
		return err
	}
	return compareDbVariables(referVars, compareVars, checkVars)
}

func compareDbVariables(referVars, compareVars map[string]string, checkVars []string) (err error) {
	var errs []error
	for _, varName := range checkVars {
		referV, r_ok := referVars[varName]
		compareV, c_ok := compareVars[varName]
		// 如果存在某个key,在某个节点查询不就输出waning
		if !(r_ok && c_ok) {
			continue
		}

		if (strings.HasPrefix(referV, "utf8_") && strings.HasPrefix(compareV, "utf8mb3_")) ||
			(strings.HasPrefix(referV, "utf8mb3_") && strings.HasPrefix(compareV, "utf8_")) ||
			(referV == "utf8" && compareV == "utf8mb3") ||
			(referV == "utf8mb3" && compareV == "utf8") {
			continue
		}

		if strings.Compare(referV, compareV) != 0 {
			errs = append(errs, fmt.Errorf("存在差异： 变量名:%s Master:%s,Slave:%s", varName, referV, compareV))
		}
	}
	return errors.Join(errs...)
}

// ResetSlave 重置从库复制元信息（默认 30s 超时），all 为 true 时执行 RESET SLAVE/REPLICA ALL；兼容 MySQL 8.4+ 语法。
func (h *DbWorker) ResetSlave(all bool) (err error) {
	sqlStr := "reset slave" // /*!50516 all */;
	if all {
		sqlStr += " all"
	}
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	_, err = h.ExecWithTimeout(time.Second*30, sqlStr)
	return
}

// StopSlave 停止从库复制线程（默认 30s 超时），兼容 MySQL 8.4+ 语法。
func (h *DbWorker) StopSlave() (err error) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Second*30)
	defer cancel()
	return h.StopSlaveContext(ctx)
}

// StopSlaveContext 在指定 ctx 超时/取消约束下停止从库复制线程，兼容 MySQL 8.4+ 语法。
func (h *DbWorker) StopSlaveContext(ctx context.Context) (err error) {
	sqlStr := "stop slave;"
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	_, err = h.Db.ExecContext(ctx, sqlStr)
	return
}

// StartSlave 启动从库复制线程（默认 30s 超时），兼容 MySQL 8.4+ 语法。
func (h *DbWorker) StartSlave() (err error) {
	sqlStr := "start slave;"
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	_, err = h.ExecWithTimeout(time.Second*30, sqlStr)
	return
}

func (h *DbWorker) StartSlaveWithThread(ioThread, sqlThread bool) (err error) {
	sqlStr := ""
	if ioThread && sqlThread {
		sqlStr = "start slave;"
	} else if ioThread {
		sqlStr = "start slave io_thread;"
	} else if sqlThread {
		sqlStr = "start slave sql_thread;"
	}

	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = strings.ReplaceAll(sqlStr, "slave", "replica")
	}
	_, err = h.ExecWithTimeout(time.Second*30, sqlStr)
	return
}

func (h *DbWorker) ResetMaster() (err error) {
	sqlStr := "reset master;"
	if cmutil.MySQLVersionCompare(h.ServerVersion, "8.4.0") >= 0 {
		sqlStr = "RESET BINARY LOGS AND GTIDS"
	}
	_, err = h.ExecWithTimeout(time.Second*30, sqlStr)
	return
}

// Grants TODO
type Grants struct {
	User  string
	Host  string
	Privs []string
}

// TableType TODO
const TableType = "Table_type"

// TablesInPrefix TODO
const TablesInPrefix = "Tables_in_"

// GetTableUniqueKeys 本地获取表的 unique key
func (h *DbWorker) GetTableUniqueKeys(dbtable string) (uniqKeys map[string][]string, err1 error) {
	sqlKeys := fmt.Sprintf(`SHOW INDEX FROM %s WHERE Key_name='PRIMARY'`, dbtable)
	result, err := h.Query(sqlKeys)
	uniqKeys = make(map[string][]string)
	if err != nil && !strings.Contains(err.Error(), "not row found") {
		return nil, fmt.Errorf("GetTableUniqueKeysRemote fail,error:%s", err.Error())
	}
	if len(result) > 0 {
		var pKey []string
		for _, row := range result {
			pKey = append(pKey, row["Column_name"].(string))
		}
		uniqKeys["PRIMARY"] = pKey
	} else { // no primary key defined, check unique key
		sqlKeys = fmt.Sprintf(`SHOW INDEX FROM %s WHERE Non_unique=0`, dbtable)
		result, err := h.Query(sqlKeys)
		if err != nil {
			return nil, fmt.Errorf("GetTableUniqueKeysRemote fail,error:%s", err.Error())
		}
		if len(result) == 0 {
			return nil, fmt.Errorf(`No PRIMARY or UNIQUE key found on table %s `, dbtable)
		}
		for _, row := range result {
			Key_name := row["Key_name"].(string)
			if _, ok := uniqKeys[Key_name]; ok {
				uniqKeys[Key_name] = append(uniqKeys[Key_name], row["Column_name"].(string))
			} else {
				var uKey []string
				uKey = append(uKey, row["Column_name"].(string))
				uniqKeys[Key_name] = uKey
			}
		}
	}
	return uniqKeys, nil
}

// GetTableUniqueKeyBest 从更多个 unique key 返回最优的唯一键
func GetTableUniqueKeyBest(uniqKeys map[string][]string) []string {
	if _, ok := uniqKeys["PRIMARY"]; ok {
		return uniqKeys["PRIMARY"]
	} else {
		// 或者列最少的unique key // 获取 not null unique key
		var uniqKeyBest []string
		colCnt := 9999
		for _, v := range uniqKeys {
			if len(v) <= colCnt {
				colCnt = len(v)
				uniqKeyBest = v
			}
		}
		return uniqKeyBest
	}
}

// GetOneTableColumns get table column info
// return {columnName1:info, columName2:info}
// info example:
//
//	DATA_TYPE:smallint  COLUMN_TYPE:smallint(5) unsigned
//	DATA_TYPE:varchar   COLUMN_TYPE:varchar(64)
//	DATA_TYPE:datetime  COLUMN_TYPE:datetime(6)
func GetOneTableColumns(dbworker *DbWorker, dbName, tblName string) (map[string]TableColumnDef, error) {
	// tblSchemas = {"dbX.tableY": {"a": {"name":"a", "pos":"1", "type":"int"}}}
	queryStr := fmt.Sprintf(
		"SELECT TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,DATA_TYPE,COLUMN_TYPE " +
			"FROM information_schema.COLUMNS WHERE TABLE_SCHEMA =? AND TABLE_NAME = ? " +
			"ORDER BY TABLE_SCHEMA,TABLE_NAME,ORDINAL_POSITION asc",
	)
	result, err := dbworker.QueryWithArgs(queryStr, dbName, tblName)
	// todo 这里的err没有正确捕捉到，比如sql执行错误
	if err != nil {
		return nil, err
	}

	if len(result) > 0 {
		tblColumns := make(map[string]TableColumnDef)
		for _, row := range result {
			colDef := TableColumnDef{
				ColName: row["COLUMN_NAME"].(string),
				ColPos:  cast.ToInt(row["ORDINAL_POSITION"].(string)),
				ColType: row["DATA_TYPE"].(string),
			}
			if strings.Contains(colDef.ColType, "int") &&
				strings.Contains(row["COLUMN_TYPE"].(string), "unsigned") {
				colDef.IntUnsigned = true
			}
			tblColumns[row["COLUMN_NAME"].(string)] = colDef
		}

		return tblColumns, nil
	}
	return nil, errors.New("table not found")
}

// GetTableColumnList get table column names info, order by position ASC
func GetTableColumnList(dbName, tblName string, dbWorker *DbWorker) ([]TableColumnDef, error) {
	queryStr := fmt.Sprintf(
		"SELECT TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,DATA_TYPE,COLUMN_TYPE " +
			"FROM information_schema.COLUMNS WHERE TABLE_SCHEMA =? AND TABLE_NAME = ? " +
			"ORDER BY TABLE_SCHEMA,TABLE_NAME,ORDINAL_POSITION asc",
	)
	result, err := dbWorker.QueryWithArgs(queryStr, dbName, tblName)
	// todo 这里的err没有正确捕捉到，比如sql执行错误
	if err != nil {
		return nil, err
	}
	if len(result) > 0 {
		tblColumns := make([]TableColumnDef, 0)

		for _, row := range result {
			colDef := TableColumnDef{
				ColName: row["COLUMN_NAME"].(string),
				ColPos:  cast.ToInt(row["ORDINAL_POSITION"].(string)),
				ColType: row["DATA_TYPE"].(string),
			}
			tblColumns = append(tblColumns, colDef)
		}
		return tblColumns, nil
	}
	return nil, errors.New("table not found")
}

// ValidateChecksum TODO
func (slaveConn *DbWorker) ValidateChecksum(allowDiffCount int, needCheckSumRd bool) (err error) {
	var cnt int
	c := fmt.Sprintf(
		"select count(distinct db, tbl) as cnt from %s.checksum where ts > date_sub(now(), interval 14 day)",
		INFODBA_SCHEMA,
	)
	if err = slaveConn.Queryxs(&cnt, c); err != nil {
		logger.Error("查询最近14天checkTable总数失败%s", err.Error())
		return err
	}
	// 如果查询不到 校验记录需要 return error
	if cnt == 0 && needCheckSumRd {
		logger.Warn("没有查询到最近14天的校验记录")
		return fmt.Errorf("主从校验记录为空")
	}

	if !needCheckSumRd {
		logger.Info("不需要检查校验记录. 获取到的CheckSum Record 总数为%d", cnt)
	}

	c = fmt.Sprintf(
		`select count(distinct db, tbl,chunk) as cnt from %s.checksum where (this_crc <> master_crc or this_cnt <> master_cnt)
		  	and ts > date_sub(now(), interval 14 day);`, INFODBA_SCHEMA,
	)

	if err = slaveConn.Queryxs(&cnt, c); err != nil {
		logger.Error("查询数据校验差异表失败: %s", err.Error())
		return err
	}

	if cnt > allowDiffCount {
		return fmt.Errorf("checksum 不同值的 chunk 个数是 %d,超过了上限 %d", cnt, allowDiffCount)
	}

	return err
}

// ReplicateDelayCheck 主从延迟检查
func (slaveConn *DbWorker) ReplicateDelayCheck(allowDelaySec int, behindExecBinLogbyte int) (err error) {
	// 检查主从同步delay binlog size
	total, err := slaveConn.TotalDelayBinlogSize()
	if err != nil {
		logger.Error("get total delay binlog size failed %s", err.Error())
		return err
	}
	if total == 0 {
		logger.Info("the total delay binlog size is 0,skip next check")
		return nil
	}
	if total > behindExecBinLogbyte {
		return fmt.Errorf("the total delay binlog size %d 超过了最大允许值 %d", total, behindExecBinLogbyte)
	}
	var delaySec, beatSec int
	// 可能有多条记录，min 取心跳最小的
	c := fmt.Sprintf("SELECT delay_sec, min(timestampdiff(SECOND, master_time, now())) beat_sec "+
		"FROM %s.master_slave_heartbeat "+
		"WHERE slave_server_id=@@server_id and slave_server_id!=master_server_id", INFODBA_SCHEMA)
	logger.Info("query slave delay sec sql: %s", c)
	if err = slaveConn.Db.QueryRow(c).Scan(&delaySec, &beatSec); err != nil {
		logger.Error("查询slave delay sec: %s", err.Error())
		return err
	}
	if beatSec > 3600 { // 360分钟没有 master_slave_heartbeat 心跳
		return fmt.Errorf("超过 %ds 没有延迟检测信号", beatSec)
	}
	if delaySec > allowDelaySec {
		return fmt.Errorf("slave 延迟时间 %ds, 超过了上限 %d", delaySec, allowDelaySec)
	}
	return
}

func (slaveConn *DbWorker) CheckDelayBytesToZero() (err error) {
	// 检查主从同步delay binlog size
	total, err := slaveConn.TotalDelayBinlogSize()
	if err != nil {
		logger.Error("get total delay binlog size failed %s", err.Error())
		return err
	}
	if total == 0 {
		logger.Info("the total delay binlog size is 0")
		return nil
	}
	logger.Info("the total delay binlog size %d is greater 0 ", total)
	return fmt.Errorf("the total delay binlog size %d is greater 0", total)
}

// CompareBinlogPos TODO
func CompareBinlogPos(masterStatus MasterStatusResp, slaveStatus ShowSlaveStatusResp) (err error) {
	// 比较从库回放到了对应主库的哪个BinLog File
	msg := fmt.Sprintf(
		"Master Current BinlogFile:%s Slave SQL Thread Exec BinlogFile:%s",
		masterStatus.File, slaveStatus.RelayMasterLogFile,
	)
	logger.Info(msg)
	if strings.Compare(masterStatus.File, slaveStatus.RelayMasterLogFile) != 0 {
		return fmt.Errorf("主从同步有差异:%s", msg)
	}
	// 比较主库的位点和从库已经回放的位点信息
	// 比较从库回放到了对应主库的哪个BinLog File
	msg = fmt.Sprintf(
		"Master Current Pos:%d Slave SQL Thread Exec Pos:%d",
		masterStatus.Position, slaveStatus.ExecMasterLogPos,
	)
	logger.Info(msg)
	if masterStatus.Position != slaveStatus.ExecMasterLogPos {
		return fmt.Errorf("主从执行的位点信息有差异%s", msg)
	}
	return err
}
