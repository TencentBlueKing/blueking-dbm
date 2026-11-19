package native

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
)

// TdbctlDbWork 封装 TenDBCluster 中控（tdbctl）节点的数据库连接与管理操作，
// 通过内嵌 DbWorker 复用基础 SQL 执行能力。
type TdbctlDbWork struct {
	DbWorker
}

// Server 对应 tdbctl 中控库 mysql.servers 表中的单条路由节点记录。
type Server struct {
	ServerName string `db:"Server_name"`
	Host       string `db:"Host"`
	Db         string `db:"Db"`
	Username   string `db:"Username"`
	Password   string `db:"Password"`
	Port       int    `db:"Port"`
	Wrapper    string `db:"Wrapper"`
}

// TsccSchemaChecksum 对应 infodba_schema.tscc_schema_checksum 表记录，
// 描述单张表的表结构一致性校验（TSCC）结果。
type TsccSchemaChecksum struct {
	Db             string          `json:"db" db:"db"`
	Tbl            string          `json:"tbl" db:"tbl"`
	Status         string          `json:"status" db:"status"`
	ChecksumResult json.RawMessage `json:"checksum_result" db:"checksum_result"`
	UpdateTime     string          `json:"update_time" db:"update_time"`
}

// SchemaCheckResult 表示单节点单表的结构校验明细结果。
type SchemaCheckResult struct {
	ServerName string `json:"Server_name" db:"Server_name"`
	Db         string `json:"Db" db:"Db"`
	Table      string `json:"Table" db:"Table"`
	Status     string `json:"Status" db:"Status"`
	Message    string `json:"Message" db:"Message"`
}

// SchemaCheckResults 表示一组表结构校验结果集合。
type SchemaCheckResults []SchemaCheckResult

// CheckResult 过滤出所有状态不为 OK（忽略大小写）的表结构不一致项。
func (rs SchemaCheckResults) CheckResult() (inconsistencyItems []SchemaCheckResult) {
	for _, r := range rs {
		if strings.Compare(strings.ToUpper(r.Status), SchemaCheckOk) == 0 {
			continue
		}
		inconsistencyItems = append(inconsistencyItems, r)
	}
	return
}

const (
	// SchemaCheckOk 表结构校验通过时的状态常量值。
	SchemaCheckOk = "OK"
)

// GetAbnormalSchemaChecksum 查询 infodba_schema.tscc_schema_checksum 中所有状态不为 OK 的异常校验记录。
func (t *TdbctlDbWork) GetAbnormalSchemaChecksum() (checksums []TsccSchemaChecksum, err error) {
	err = t.Queryx(&checksums, "select * from  infodba_schema.tscc_schema_checksum where status != ? ", SchemaCheckOk)
	return
}

// GetConn 使用当前 Server 的 Host/Port/Username/Password 建立到该节点的 DbWorker 连接。
func (s *Server) GetConn() (conn *DbWorker, err error) {
	return InsObject{
		Host: s.Host,
		Port: s.Port,
		User: s.Username,
		Pwd:  s.Password,
	}.Conn()
}

// Opendb 使用当前 Server 的认证信息打开指定数据库（dbName）的原生 *sql.DB 连接。
func (s *Server) Opendb(dbName string) (conn *sql.DB, err error) {
	return Opendb(s.GetEndPoint(), s.Username, s.Password, dbName)
}

// GetEndPoint 返回 "host:port" 格式的节点地址字符串。
func (s *Server) GetEndPoint() string {
	return fmt.Sprintf("%s:%d", s.Host, s.Port)
}

// GetAlterNodeSql 生成修改 tdbctl 节点路由信息的 SQL 语句（TDBCTL ALTER NODE）。
// serverName 为待修改的 mysql.servers 节点名，以当前 Server 的连接信息作为新目标；
// withSync 为 true 时追加 "WITH SYNC" 子句以同步路由到其他节点。
func (s *Server) GetAlterNodeSql(serverName string, withSync bool) string {
	sqlStr := fmt.Sprintf("TDBCTL ALTER NODE %s options(user '%s', password '%s', host '%s', port %d)",
		serverName,
		s.Username,
		s.Password, s.Host, s.Port)
	if withSync {
		sqlStr += " WITH SYNC"
	}
	return sqlStr + " ;"
}

// mysql.servers 中各类节点的 Server_name 命名前缀常量。
const (
	SHARDPREFIX         = "SPT"
	SLAVE_SHARDPREFIX   = "SPT_SLAVE"
	SPIDER_PREFIX       = "SPIDER"
	SPIDER_SLAVE_PREFIX = "SPIDER_SLAVE"
	TDBCTL_PREFIX       = "TDBCTL"
)

// SvrNameIsTdbctl 判断 svrName 是否为 tdbctl 中控节点（匹配 ^TDBCTL\d+）。
func SvrNameIsTdbctl(svrName string) bool {
	return matchPrefixPattern(TDBCTL_PREFIX, svrName)
}

// SvrNameIsMasterShard 判断 svrName 是否为后端主分片节点（匹配 ^SPT\d+）。
func SvrNameIsMasterShard(svrName string) bool {
	return matchPrefixPattern(SHARDPREFIX, svrName)
}

// SvrNameIsSlaveShard 判断 svrName 是否为后端从分片节点（匹配 ^SPT_SLAVE\d+）。
func SvrNameIsSlaveShard(svrName string) bool {
	return matchPrefixPattern(SLAVE_SHARDPREFIX, svrName)
}

// SvrNameIsSlaveSpiderShard 判断 svrName 是否为 slave spider 节点（匹配 ^SPIDER_SLAVE\d+）。
func SvrNameIsSlaveSpiderShard(svrName string) bool {
	return matchPrefixPattern(SPIDER_SLAVE_PREFIX, svrName)
}

// SvrNameIsMasterSpiderShard 判断 svrName 是否为 master spider 节点（匹配 ^SPIDER\d+）。
func SvrNameIsMasterSpiderShard(svrName string) bool {
	return matchPrefixPattern(SPIDER_PREFIX, svrName)
}

// matchPrefixPattern 判断 svrName 是否以指定前缀 pattern 后紧跟至少一位数字开头。
func matchPrefixPattern(pattern string, svrName string) bool {
	re := regexp.MustCompile(fmt.Sprintf(`^%s(\d+)`, pattern))
	return re.MatchString(svrName)
}

// GetMasterShardNameByShardNum 按编号拼接节点名（当前实现使用 SPIDER_PREFIX + num）。
func GetMasterShardNameByShardNum(num string) string {
	return SPIDER_PREFIX + num
}

// GetSlaveShardNameByShardNum 按分片编号拼接后端从分片节点名（SPT_SLAVE + num）。
func GetSlaveShardNameByShardNum(num string) string {
	return SLAVE_SHARDPREFIX + num
}

// GetSlaveShardNameByMasterShardName 根据后端主分片节点名（如 SPT0）推导对应的从分片节点名（如 SPT_SLAVE0）。
func GetSlaveShardNameByMasterShardName(masterShardName string) string {
	num := GetShardNumberFromMasterServerName(masterShardName)
	return GetSlaveShardNameByShardNum(num)
}

// GetShardNumberFromMasterServerName 从主分片节点名中移除 "SPT" 前缀以提取分片编号。
func GetShardNumberFromMasterServerName(serverName string) string {
	m := regexp.MustCompile(SHARDPREFIX)
	return m.ReplaceAllString(serverName, "")
}

// GetShardNumberFromSlaveServerName 从从分片节点名中移除 "SPT_SLAVE" 前缀以提取分片编号。
func GetShardNumberFromSlaveServerName(serverName string) string {
	m := regexp.MustCompile(SLAVE_SHARDPREFIX)
	return m.ReplaceAllString(serverName, "")
}

// AlterNode 在中控上直接执行 tdbctl alter node 修改指定节点的连接信息，返回受影响行数与错误。
func (t *TdbctlDbWork) AlterNode(server_name string, user, password, host string, port int) (int64, error) {
	return t.Exec("tdbctl alter node  ? options(user ?,password ?,host ?,port ?)", server_name, user, password, host,
		port)
}

// SelectServers 查询中控 mysql.servers 表中的全部路由节点记录。
func (t *TdbctlDbWork) SelectServers() (servers []Server, err error) {
	err = t.Queryx(&servers, "select * from  mysql.servers")
	return
}

// GetBlockingCheckNode 获取需要阻塞检查的节点（Wrapper 为 SPIDER、SPIDER_SLAVE 或 mysql）。
func (t *TdbctlDbWork) GetBlockingCheckNode() (servers []Server, err error) {
	err = t.Queryx(&servers, "select * from  mysql.servers where Wrapper in ('SPIDER','SPIDER_SLAVE','mysql')")
	return
}

// GetMasterSpiderNodes 获取所有 master spider 节点（Wrapper='SPIDER'）。
func (t *TdbctlDbWork) GetMasterSpiderNodes() (servers []Server, err error) {
	err = t.Queryx(&servers, "select  * from  mysql.servers  where Wrapper in ('SPIDER');")
	return
}

// GetSlaveSpiderNodes 获取所有 slave spider 节点（Wrapper='SPIDER_SLAVE'）。
func (t *TdbctlDbWork) GetSlaveSpiderNodes() (servers []Server, err error) {
	err = t.Queryx(&servers, "select  * from  mysql.servers  where Wrapper in ('SPIDER_SLAVE');")
	return
}

// GetSpiderNode 按 host 和 port 查询指定的 spider 节点（Wrapper 为 SPIDER 或 SPIDER_SLAVE）。
func (t *TdbctlDbWork) GetSpiderNode(host string, port int) (server Server, err error) {
	err = t.Get(&server,
		"select  * from  mysql.servers  where Host = ? and Port = ? and Wrapper in ('SPIDER','SPIDER_SLAVE')", host,
		port)
	return
}

// get_exec_special_node_cmd 构造通过中控转发 SQL 到指定后端节点执行的命令前缀：
// `TDBCTL CONNECT NODE <serverName> EXECUTE`。
func (t *TdbctlDbWork) get_exec_special_node_cmd(serverName string) string {
	return fmt.Sprintf("TDBCTL CONNECT NODE %s EXECUTE", serverName)
}

// GetSingleGlobalVar 通过中控转发到指定 serverName 节点，查询单个全局系统变量 varName 的值。
func (t *TdbctlDbWork) GetSingleGlobalVar(serverName, varName string) (val string, err error) {
	var item MySQLGlobalVariableItem
	if err = t.Queryxs(&item, fmt.Sprintf("%s 'show global variables like \"%s\"'", t.get_exec_special_node_cmd(
		serverName), varName)); err != nil {
		return "", err
	}
	return item.Value, nil
}

// QueryGlobalVariables 通过中控转发到指定 serverName 节点，查询其全部全局变量并返回键值映射。
// 单行扫描失败时跳过该行继续解析其余变量。
func (t *TdbctlDbWork) QueryGlobalVariables(serverName string) (map[string]string, error) {
	result := make(map[string]string)
	rows, err := t.Db.Query(fmt.Sprintf(" %s 'SHOW GLOBAL VARIABLES'", t.get_exec_special_node_cmd(
		serverName)))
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

// MySQLVarsCompare 对比参照实例（referInsConn）与中控路由节点（serverName）在 checkVars 列表中的全局变量差异。
func (t *TdbctlDbWork) MySQLVarsCompare(serverName string, referInsConn *DbWorker, checkVars []string) (err error) {
	referVars, err := referInsConn.QueryGlobalVariables()
	if err != nil {
		return err
	}
	compareVars, err := t.QueryGlobalVariables(serverName)
	if err != nil {
		return err
	}
	return compareDbVariables(referVars, compareVars, checkVars)
}

// ShowSlaveStatus 通过中控节点转发（TDBCTL CONNECT NODE <serverName> EXECUTE）
// 在指定后端节点上执行 `show slave status` 并返回复制状态。
// serverName 为 mysql.servers 中注册的节点名称（如 SPT0、SPT_SLAVE0）。
func (t *TdbctlDbWork) ShowSlaveStatus(serverName string) (data ShowSlaveStatusResp, err error) {
	err = t.Queryxs(&data, fmt.Sprintf("%s 'show slave status'", t.get_exec_special_node_cmd(serverName)))
	return
}

// ShowMasterStatus 通过中控节点转发（TDBCTL CONNECT NODE <serverName> EXECUTE）
// 在指定后端节点上执行 `show master status` 并返回主库 binlog 位点信息。
// serverName 为 mysql.servers 中注册的节点名称。
func (t *TdbctlDbWork) ShowMasterStatus(serverName string) (data MasterStatusResp, err error) {
	err = t.Queryxs(&data, fmt.Sprintf("%s 'show master status'", t.get_exec_special_node_cmd(serverName)))
	return
}

// LockTables 通过中控节点转发（TDBCTL CONNECT NODE <serverName> EXECUTE）
// 在指定后端节点上执行 `lock table with read lock`。
// serverName 为 mysql.servers 中注册的节点名称；仅返回执行错误（data 保持零值）。
func (t *TdbctlDbWork) LockTables(serverName string) (data MasterStatusResp, err error) {
	_, err = t.Exec(fmt.Sprintf("%s 'lock table with read lock'", t.get_exec_special_node_cmd(serverName)))
	return
}
