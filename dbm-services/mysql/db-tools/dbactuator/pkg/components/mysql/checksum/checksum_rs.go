package checksum

import (
	"bytes"
	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/reverseapi/define"
	reversepkg "dbm-services/common/reverseapi/pkg"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/mysql/common"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/tools"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/db_table_filter"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/pingcap/errors"
	"gopkg.in/yaml.v2"
)

// noinspection GoNameStartsWithPackageName
type ChecksumRsComp struct {
	GeneralParam *components.GeneralParam `json:"general"`
	Params       *ChecksumRsParam         `json:"extend"`
	tools        *tools.ToolSet
	checksumRsCtx
}

// noinspection GoNameStartsWithPackageName
type ChecksumRsParam struct {
	BkBizId       int64    `json:"bk_biz_id"`
	ClusterId     int64    `json:"cluster_id"`
	ImmuteDomain  string   `json:"immute_domain"`
	SourceIp      string   `json:"master_ip"`
	SourcePort    int      `json:"master_port"`
	DbPatterns    []string `json:"db_patterns"`    // 库表过滤选项
	IgnoreDbs     []string `json:"ignore_dbs"`     // 库表过滤选项
	TablePatterns []string `json:"table_patterns"` // 库表过滤选项
	IgnoreTables  []string `json:"ignore_tables"`  // 库表过滤选项
	RuntimeHour   int      `json:"runtime_hour"`   // 校验运行时长
	WorkspaceDB   string   `json:"workspace_db"`
	TargetAddrs   []struct {
		Ip   string `json:"ip"`
		Port int    `json:"port"`
	} `json:"slaves"` // 目标
	DtsMasterAddr  string   `json:"dts_master_addr"`
	SystemDbs      []string `json:"system_dbs"`
	StageDBHeader  string   `json:"stage_db_header"`
	RollbackDBTail string   `json:"rollback_db_tail"`
}

type checksumRsCtx struct {
	uid            string
	checksumBinary string
	bkCloudId      int64
	nginxAddrs     []string
	cfgFilePath    string
}

func (c *ChecksumRsComp) Init(uid string) (err error) {
	c.uid = uid

	tl, err := tools.NewToolSetWithPick(tools.ToolMysqlTableChecksum)
	if err != nil {
		logger.Error(err.Error())
		return err
	}
	binary, err := tl.Get(tools.ToolMysqlTableChecksum)
	if err != nil {
		logger.Error("get %s failed: %s", tools.ToolMysqlTableChecksum, err.Error())
		return err
	}
	c.checksumBinary = binary

	bkCloudId, nginxAddrs, err := readNginxProxyAddrs()
	if err != nil {
		logger.Error(err.Error())
		return err
	}

	c.bkCloudId = bkCloudId
	c.nginxAddrs = nginxAddrs

	return nil
}

func (c *ChecksumRsComp) GenerateConfig() (err error) {
	err = c.genConfigTemplate()
	if err != nil {
		logger.Error(err.Error())
		return err
	}

	err = c.patchConfigFile()
	if err != nil {
		logger.Error(err.Error())
		return err
	}

	return nil
}

func (c *ChecksumRsComp) DoChecksum() (err error) {
	const stopWaitTimeout = 30 * time.Second
	deadline := time.Now().Add(stopWaitTimeout)
	backoff := time.Second
	for {
		stopOut, stopErrOut, stopErr := c.runAsMysql("-c", c.cfgFilePath, "terminate")
		if stopErr == nil {
			logger.Info("residual checksum task stopping: %s", strings.TrimSpace(string(stopOut)))
		} else if strings.Contains(string(stopErrOut), "not stoppable") {
			return fmt.Errorf(
				"residual checksum task on port %d is not stoppable: %s",
				c.Params.SourcePort, strings.TrimSpace(string(stopErrOut)),
			)
		} else if strings.Contains(string(stopErrOut), "instance not running") {
			logger.Info("no residual checksum task on port %d", c.Params.SourcePort)
			break
		} else {
			logger.Warn("stop residual checksum task failed: %s, %s", stopErr.Error(), string(stopErrOut))
			break
		}

		remaining := time.Until(deadline)
		if remaining <= 0 {
			logger.Warn(
				"residual checksum task on port %d still running after %s",
				c.Params.SourcePort, stopWaitTimeout,
			)
			break
		}
		if backoff > remaining {
			backoff = remaining
		}
		time.Sleep(backoff)
		backoff *= 2
	}

	stdout, stderr, err := c.runAsMysql("-c", c.cfgFilePath)
	if err != nil {
		logger.Error("checksum failed: %s, %s", err.Error(), string(stderr))
		return errors.Wrap(err, string(stderr))
	}

	o := make(map[string]string)
	o["raw_checksum_report"] = string(stdout)
	b, _ := json.Marshal(o)
	fmt.Println(components.WrapperOutputString(string(b)))
	return nil
}

// runAsMysql 以 mysql 用户身份执行 mysql-table-checksum 命令
func (c *ChecksumRsComp) runAsMysql(args ...string) (stdout, stderr []byte, err error) {
	cmd := exec.Command(c.checksumBinary, args...)
	cmd.Dir = cst.ChecksumInstallPath
	logger.Info(cmd.String())

	uid, gid, err := cmutil.GetOSUserId("mysql")
	if err != nil {
		return nil, nil, err
	}
	if os.Getuid() != uid {
		if os.Getuid() != 0 {
			return nil, nil, fmt.Errorf("current user is not root, cannot switch to mysql")
		}
		cmd.SysProcAttr = &syscall.SysProcAttr{
			Credential: &syscall.Credential{
				Uid: uint32(uid),
				Gid: uint32(gid),
			},
		}
	}

	var outBuf, errBuf bytes.Buffer
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf
	err = cmd.Run()
	return outBuf.Bytes(), errBuf.Bytes(), err
}
func (c *ChecksumRsComp) Example() any {
	return ChecksumRsComp{
		GeneralParam: &components.GeneralParam{
			RuntimeAccountParam: components.RuntimeAccountParam{
				MySQLAccountParam: common.AccountMonitorExample,
			},
		},
		Params: &ChecksumRsParam{
			BkBizId:       1,
			ClusterId:     1,
			ImmuteDomain:  "example.db.com",
			SourceIp:      "127.0.0.1",
			SourcePort:    20000,
			DbPatterns:    []string{"db1%", "db2%"},
			IgnoreDbs:     []string{"db11", "db22"},
			TablePatterns: []string{"tb_role%", "tb_mail%"},
			IgnoreTables:  []string{"tb_role1", "tb_mail10"},
			RuntimeHour:   2,
			WorkspaceDB:   "infodba_schema",
			TargetAddrs: []struct {
				Ip   string `json:"ip"`
				Port int    `json:"port"`
			}{
				{Ip: "127.0.0.2", Port: 20000},
			},
			DtsMasterAddr: "127.0.0.9:18301",
		},
	}
}

func (c *ChecksumRsComp) genConfigTemplate() (err error) {
	args := []string{
		"gen-config", "ticket",
		"--ticket-id", c.uid,
		"--bk-cloud-id", strconv.FormatInt(c.bkCloudId, 10),
		"--nginx-address", strings.Join(c.nginxAddrs, ","),
	}
	if c.Params.SourcePort > 0 {
		args = append(args, "--port", strconv.Itoa(c.Params.SourcePort))
	}

	stdout, stderr, err := c.runAsMysql(args...)
	if err != nil {
		logger.Error("gen-config failed: %s, %s", err.Error(), string(stderr))
		return errors.Wrap(err, string(stderr))
	}
	logger.Info("gen-config output: %s", string(stdout))

	c.cfgFilePath = filepath.Join(
		cst.ChecksumInstallPath,
		fmt.Sprintf("checksum_%d_%s.yaml", c.Params.SourcePort, c.uid),
	)
	return nil
}

func (c *ChecksumRsComp) patchConfigFile() (err error) {
	content, err := os.ReadFile(c.cfgFilePath)
	if err != nil {
		logger.Error("read %s failed: %s", c.cfgFilePath, err.Error())
		return err
	}
	cfg := &rsChecksumConfig{}
	if err = yaml.Unmarshal(content, cfg); err != nil {
		logger.Error("parse %s failed: %s", c.cfgFilePath, err.Error())
		return err
	}
	cfg.Enable = true
	//cfg.WithJitterSleep = false
	cfg.Stoppable = false
	cfg.Username = c.GeneralParam.RuntimeAccountParam.ChecksumUser
	cfg.Password = c.GeneralParam.RuntimeAccountParam.ChecksumPwd
	cfg.Workspace.Db = c.Params.WorkspaceDB
	if len(c.Params.TargetAddrs) > 0 {
		lead := c.Params.TargetAddrs[0]
		cfg.LeadTarget = rsTargetAddress{Host: lead.Ip, Port: lead.Port}
		cfg.OtherTargets = make([]rsTargetAddress, 0, len(c.Params.TargetAddrs)-1)
		for _, addr := range c.Params.TargetAddrs[1:] {
			cfg.OtherTargets = append(
				cfg.OtherTargets,
				rsTargetAddress{Host: addr.Ip, Port: addr.Port},
			)
		}
	}
	if c.Params.DtsMasterAddr != "" {
		dts, err := parseHostPort(c.Params.DtsMasterAddr)
		if err != nil {
			logger.Error(err.Error())
			return err
		}
		cfg.LeadTarget.DtsMasterAddr = &dts
		for i := range cfg.OtherTargets {
			cfg.OtherTargets[i].DtsMasterAddr = &dts
		}
	}

	ignoreDbs := append([]string{}, c.Params.IgnoreDbs...)
	ignoreDbs = append(ignoreDbs, c.Params.SystemDbs...)
	if c.Params.StageDBHeader != "" {
		ignoreDbs = append(ignoreDbs, fmt.Sprintf(`%s%%`, c.Params.StageDBHeader))
	}
	ignoreDbs = append(ignoreDbs, `bak_%`)
	if c.Params.RollbackDBTail != "" {
		ignoreDbs = append(ignoreDbs, fmt.Sprintf(`%%%s`, c.Params.RollbackDBTail))
	}

	databases, databasesRegex := splitPatterns(c.Params.DbPatterns)
	ignoreDatabases, ignoreDatabasesRegex := splitPatterns(ignoreDbs)
	tables, tablesRegex := splitPatterns(c.Params.TablePatterns)
	ignoreTables, ignoreTablesRegex := splitPatterns(c.Params.IgnoreTables)

	cfg.FilterConfig.Databases = databases
	cfg.FilterConfig.DatabasesRegex = databasesRegex
	cfg.FilterConfig.IgnoreDatabases = ignoreDatabases
	cfg.FilterConfig.IgnoreDatabasesRegex = ignoreDatabasesRegex
	cfg.FilterConfig.Tables = tables
	cfg.FilterConfig.TablesRegex = tablesRegex
	cfg.FilterConfig.IgnoreTables = ignoreTables
	cfg.FilterConfig.IgnoreTablesRegex = ignoreTablesRegex

	data, err := yaml.Marshal(cfg)
	if err != nil {
		logger.Error("marshal %s failed: %s", c.cfgFilePath, err.Error())
		return err
	}
	if err = os.WriteFile(c.cfgFilePath, data, 0644); err != nil {
		logger.Error("write %s failed: %s", c.cfgFilePath, err.Error())
		return err
	}
	return nil
}

func readNginxProxyAddrs() (int64, []string, error) {
	fp := filepath.Join(define.DefaultCommonConfigDir, define.DefaultNginxProxyAddrsFileName)
	addrs, err := reversepkg.ReadNginxProxyAddrs(fp)
	if err != nil {
		return 0, nil, err
	}
	if len(addrs) == 0 {
		return 0, nil, fmt.Errorf("empty nginx proxy addrs: %s", fp)
	}

	var bkCloudId int64
	for _, addr := range addrs {
		parts := strings.Split(strings.TrimSpace(addr), ":")
		if len(parts) == 3 {
			bkCloudId, err = strconv.ParseInt(parts[0], 10, 64)
			if err != nil {
				return 0, nil, errors.Wrapf(err, "bad bk cloud id in nginx addr: %s", addr)
			}
			break
		}
	}
	return bkCloudId, addrs, nil
}

// splitPatterns 对齐 SetFilter：不含通配符的进普通列表，含通配符的转正则以 | 拼接
func splitPatterns(ps []string) ([]string, *string) {
	plain := make([]string, 0, len(ps))
	var globs []string
	for _, p := range ps {
		if db_table_filter.ContainGlob(p) {
			globs = append(globs, p)
		} else {
			plain = append(plain, p)
		}
	}
	if len(globs) == 0 {
		return plain, nil
	}
	r := strings.Join(db_table_filter.ReplaceGlobs(globs), "|")
	return plain, &r
}

func parseHostPort(addr string) (rsAddress, error) {
	host, portStr, err := net.SplitHostPort(strings.TrimSpace(addr))
	if err != nil {
		return rsAddress{}, errors.Wrapf(err, "bad addr: %s", addr)
	}
	port, err := strconv.Atoi(portStr)
	if err != nil {
		return rsAddress{}, errors.Wrapf(err, "bad port in addr: %s", addr)
	}
	return rsAddress{Host: host, Port: port}, nil
}

type rsChecksumConfig struct {
	BkBizId         int64             `yaml:"bk_biz_id"`
	Cluster         rsCluster         `yaml:"cluster"`
	InnerRole       string            `yaml:"inner_role"`
	Schedule        string            `yaml:"schedule"`
	ApiUrl          string            `yaml:"api_url"`
	Enable          bool              `yaml:"enable"`
	Resume          bool              `yaml:"resume"`
	AutoRenew       bool              `yaml:"auto_renew"`
	WithCrc         bool              `yaml:"with_crc"`
	WithJitterSleep bool              `yaml:"with_jitter_sleep"`
	KeepAllResult   bool              `yaml:"keep_all_result"`
	KeepIterDb      bool              `yaml:"keep_iter_db"`
	Synced          bool              `yaml:"synced"`
	Stoppable       bool              `yaml:"stoppable"`
	IndexOrder      string            `yaml:"index_order"`
	Username        string            `yaml:"username"`
	Password        string            `yaml:"password"`
	ChunkSize       string            `yaml:"chunk_size"`
	ReSplit         string            `yaml:"re_split"`
	ReSplitFactor   float64           `yaml:"re_split_factor"`
	Timeout         string            `yaml:"timeout"`
	Source          rsAddress         `yaml:"source"`
	LeadTarget      rsTargetAddress   `yaml:"lead_target"`
	OtherTargets    []rsTargetAddress `yaml:"other_targets"`
	Workspace       rsWorkspace       `yaml:"workspace"`
	FilterConfig    rsFilterConfig    `yaml:"filter_config"`
	TableMapConfig  []rsTableMapEntry `yaml:"table_map_config,omitempty"`
	AlignSnapshot   rsAlignSnapshot   `yaml:"align_snapshot"`
	Throttle        rsThrottle        `yaml:"throttle"`
	LogConfig       rsLogConfig       `yaml:"log_config"`
}

type rsCluster struct {
	Id           int64  `yaml:"id"`
	ImmuteDomain string `yaml:"immute_domain"`
}

type rsAddress struct {
	Host string `yaml:"host"`
	Port int    `yaml:"port"`
}

type rsTargetAddress struct {
	Host          string     `yaml:"host"`
	Port          int        `yaml:"port"`
	DtsMasterAddr *rsAddress `yaml:"dts_master_addr,omitempty"`
}

type rsWorkspace struct {
	Db           string `yaml:"db"`
	ChunkIterTbl string `yaml:"chunk_iter_tbl"`
	ResultTbl    string `yaml:"result_tbl"`
}

type rsFilterConfig struct {
	Databases            []string `yaml:"databases"`
	Tables               []string `yaml:"tables"`
	IgnoreDatabases      []string `yaml:"ignore_databases"`
	IgnoreTables         []string `yaml:"ignore_tables"`
	DatabasesRegex       *string  `yaml:"databases_regex"`
	TablesRegex          *string  `yaml:"tables_regex"`
	IgnoreDatabasesRegex *string  `yaml:"ignore_databases_regex"`
	IgnoreTablesRegex    *string  `yaml:"ignore_tables_regex"`
}

type rsTableMapEntry struct {
	Source string `yaml:"source"`
	Target string `yaml:"target"`
}

type rsAlignSnapshot struct {
	LockWaitTimeout       string `yaml:"lock_wait_timeout"`
	WaitSlaveUntilTimeout string `yaml:"wait_slave_until_timeout"`
	ReAlignInterval       string `yaml:"re_align_interval"`
	CommitTimeout         string `yaml:"commit_timeout"`
	StopSlaveWaitTimeout  string `yaml:"stop_slave_wait_timeout"`
}

type rsThrottle struct {
	WaitTimeout string            `yaml:"wait_timeout"`
	Metrics     rsThrottleMetrics `yaml:"metrics"`
}

type rsThrottleMetrics struct {
	ThreadRunning uint64 `yaml:"thread_running"`
}

type rsLogConfig struct {
	Level     string `yaml:"level"`
	Path      string `yaml:"path"`
	ToConsole bool   `yaml:"to_console"`
}
