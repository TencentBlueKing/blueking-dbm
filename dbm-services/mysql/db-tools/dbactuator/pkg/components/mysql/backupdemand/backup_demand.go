// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package backupdemand

import (
	"bufio"
	"dbm-services/common/reverseapi/define"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components/peripheraltools/v2/dbbackup"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"dbm-services/mysql/db-tools/dbactuator/pkg/native"

	"github.com/pkg/errors"
	"github.com/shirou/gopsutil/v4/process"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/dbactuator/pkg/components"
	"dbm-services/mysql/db-tools/dbactuator/pkg/core/cst"
	"dbm-services/mysql/db-tools/dbactuator/pkg/tools"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/db_table_filter"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/dbareport"

	"gopkg.in/ini.v1"

	"dbm-services/common/go-pubpkg/logger"
)

type Component struct {
	GeneralParam *components.GeneralParam `json:"general"`
	Params       *Param                   `json:"extend"`
	tools        *tools.ToolSet
	context      `json:"-"`
}

type Param struct {
	Host       string   `json:"host" validate:"required,ip"`
	Port       int      `json:"port" validate:"required,gte=3306,lt=65535"`
	Role       string   `json:"role" validate:"required"`
	ShardID    int      `json:"shard_id"`
	BackupType string   `json:"backup_type" validate:"required"`
	BackupGSD  []string `json:"backup_gsd" validate:"required"` // [grant, schema, data]
	// BackupFileTag file tag for backup system to file expires
	BackupFileTag string `json:"backup_file_tag"`
	BackupId      string `json:"backup_id" validate:"required"`
	BillId        string `json:"bill_id" validate:"required"`
	// IsFullBackup 是否全量备份, yes,no,auto
	// 在单节点值迁移表结构场景下，伪装表结构为全备，可用于全备恢复
	IsFullBackup    string   `json:"is_full_backup"`
	CustomBackupDir string   `json:"custom_backup_dir"`
	DbPatterns      []string `json:"db_patterns"`
	IgnoreDbs       []string `json:"ignore_dbs"`
	TablePatterns   []string `json:"table_patterns"`
	IgnoreTables    []string `json:"ignore_tables"`
	// RunBackupAsUser default is mysql user
	// because actor may run as root,
	// and backup need to run as mysql user for backup_client or expecting backup_dir is mysql
	RunBackupAsUser string `json:"run_backup_as_user"`

	backupUserUid int
	backupUserGid int
}

type context struct {
	backupConfigPath string
	now              time.Time
	statusReportPath string
	reportPath       string
	backupPort       int    // 当在 spider master备份时, 会有 [25000, 26000] 两个端口
	backupDir        string //只是兼容tbinlogdumper的备份日志输出，存储备份目录信息，没有任何处理逻辑
	db               *native.DbWorker
}

type Report struct {
	Result *dbareport.IndexContent `json:"report_result"`
	//Status *dbareport.BackupStatus `json:"report_status"`
}

func (c *Component) Init() (err error) {
	c.Params.Role = strings.ToUpper(c.Params.Role)

	c.tools, err = tools.NewToolSetWithPick(tools.ToolDbbackupGo)
	if err != nil {
		logger.Error("init toolset failed: %s", err.Error())
		return err
	}

	c.now = time.Now()
	c.backupPort = c.Params.Port
	c.backupConfigPath = filepath.Join(
		cst.BK_PKG_INSTALL_PATH,
		fmt.Sprintf("dbactuator-%s", c.Params.BillId),
		fmt.Sprintf("dbbackup.%d.%s.ini", c.Params.Port, c.Params.BackupId),
	)

	c.db, err = native.InsObject{
		Host: c.Params.Host,
		Port: c.backupPort,
		User: c.GeneralParam.RuntimeAccountParam.MonitorUser,
		Pwd:  c.GeneralParam.RuntimeAccountParam.MonitorPwd,
	}.Conn()
	if err != nil {
		logger.Error("init db connection failed: %s", err.Error())
		return err
	}
	if c.Params.RunBackupAsUser == "" {
		c.Params.RunBackupAsUser = "mysql"
	}
	if mysqlUid, mysqlGid, err := cmutil.GetOSUserId("mysql"); err == nil {
		c.Params.backupUserUid = mysqlUid
		c.Params.backupUserGid = mysqlGid
	} else {
		logger.Error("get mysql uid failed: %s", err.Error())
		return err
	}
	return nil
}

func (c *Component) GenerateBackupConfig() (err error) {
	dailyBackupConfigPath := filepath.Join(
		cst.DbbackupGoInstallPath,
		fmt.Sprintf("dbbackup.%d.ini", c.backupPort),
	)

	// 如果配置文件不存在就给新生成一个
	_, err = os.Stat(dailyBackupConfigPath)
	if err != nil {
		if os.IsNotExist(err) {
			f, err := os.OpenFile(
				filepath.Join(define.DefaultCommonConfigDir, define.DefaultNginxProxyAddrsFileName),
				os.O_RDONLY, os.ModePerm,
			)
			if err != nil {
				logger.Error("open nginx proxy addrs file failed: %s", err.Error())
				return err
			}
			defer func() {
				_ = f.Close()
			}()

			var bkCloudId int64 = 0
			var nginxAddrs []string

			scanner := bufio.NewScanner(f)
			for scanner.Scan() {
				line := scanner.Text()
				splitLine := strings.Split(line, ":")
				switch len(splitLine) {
				case 2:
					nginxAddrs = append(nginxAddrs, line)
				case 3:
					bkCloudId, err = strconv.ParseInt(splitLine[0], 10, 64)
					if err != nil {
						logger.Error("bad nginx bk cloud id: %s", line)
						return err
					}
					nginxAddrs = append(nginxAddrs, fmt.Sprintf("%s:%s", splitLine[1], splitLine[2]))
				default:
					err = fmt.Errorf("invalid nginx addrs file: %s", line)
					logger.Error(err.Error())
					return err
				}
			}
			if err := scanner.Err(); err != nil {
				logger.Error("read nginx proxy addrs file failed: %s", err.Error())
				return err
			}

			err = dbbackup.GenConfig(bkCloudId, nginxAddrs, []int{c.Params.Port})
			if err != nil {
				logger.Error("gen dbbackup config failed: %s", err.Error())
				return err
			}
			logger.Info("gen dbbackup config: %s success", dailyBackupConfigPath)
		} else {
			logger.Error("backup config file %s stat failed: %s", dailyBackupConfigPath, err.Error())
			return err
		}
	}

	dailyBackupConfigFile, err := ini.LoadSources(
		ini.LoadOptions{
			PreserveSurroundedQuote: true,
			IgnoreInlineComment:     true,
			AllowBooleanKeys:        true,
			AllowShadows:            true,
		}, dailyBackupConfigPath,
	)
	if err != nil {
		logger.Error("load %s failed: %s", dailyBackupConfigPath, err.Error())
		return err
	}

	var backupConfig config.BackupConfig
	err = dailyBackupConfigFile.MapTo(&backupConfig)
	if err != nil {
		logger.Error("map %s to struct failed: %s", dailyBackupConfigPath, err.Error())
		return err
	}
	if backupConfig.Public.EncryptOpt == nil {
		// 指针类型，避免错误 reflect: call of reflect.Value.Type on zero Value
		backupConfig.Public.EncryptOpt = &cmutil.EncryptOpt{}
	}
	if backupConfig.LogicalBackup.TrxConsistencyOnly == nil {
		backupConfig.LogicalBackup.TrxConsistencyOnly = &config.TruePtr
	}
	backupConfig.Public.BackupType = c.Params.BackupType
	backupConfig.Public.BackupTimeOut = ""
	backupConfig.Public.BillId = c.Params.BillId
	backupConfig.Public.BackupId = c.Params.BackupId
	backupConfig.Public.IsFullBackup = c.Params.IsFullBackup
	backupConfig.Public.DataSchemaGrant = strings.Join(c.Params.BackupGSD, ",")
	backupConfig.Public.ShardValue = c.Params.ShardID
	if backupConfig.BackupClient.EnableBackupClient != "no" && c.Params.BackupFileTag != "" {
		backupConfig.BackupClient.FileTag = c.Params.BackupFileTag
	}

	backupConfig.LogicalBackup.Regex = ""
	if c.Params.BackupType == "logical" {
		backupConfig.LogicalBackup.UseMysqldump = "auto"
		ignoreDbs := slices.DeleteFunc(
			native.DBSys, func(s string) bool {
				return s == "infodba_schema"
			},
		)
		ignoreDbs = append(ignoreDbs, c.Params.IgnoreDbs...)
		backupConfig.LogicalBackup.Databases = strings.Join(c.Params.DbPatterns, ",")
		backupConfig.LogicalBackup.ExcludeDatabases = strings.Join(ignoreDbs, ",")
		backupConfig.LogicalBackup.Tables = strings.Join(c.Params.TablePatterns, ",")
		backupConfig.LogicalBackup.ExcludeTables = strings.Join(c.Params.IgnoreTables, ",")

		tf, err := db_table_filter.NewFilter(
			c.Params.DbPatterns, c.Params.TablePatterns,
			ignoreDbs, c.Params.IgnoreTables,
		)
		if err != nil {
			logger.Error("create table filter failed: %s", err.Error())
			return err
		}
		backupConfig.LogicalBackup.Regex = tf.TableFilterRegex()
	}

	if c.Params.CustomBackupDir != "" {
		backupConfig.Public.BackupDir = filepath.Join(
			backupConfig.Public.BackupDir,
			fmt.Sprintf(
				"%s_%s_%d_%s",
				c.Params.CustomBackupDir,
				c.now.Format("20060102150405"),
				c.backupPort,
				c.Params.BackupId,
			),
		)

		if err := os.Mkdir(backupConfig.Public.BackupDir, 0755); err != nil {
			logger.Error("mkdir %s failed: %s", backupConfig.Public.BackupDir, err.Error())
			return err
		} else {
			err = os.Chown(backupConfig.Public.BackupDir, c.Params.backupUserUid, c.Params.backupUserGid)
			if err != nil {
				logger.Error("backupDir chown %s failed: %s", backupConfig.Public.BackupDir, err.Error())
				return err
			}
		}
	}
	// 增加为tbinlogdumper做库表备份的日志输出，保存流程上下文
	c.backupDir = backupConfig.Public.BackupDir

	backupConfigFile := ini.Empty()
	err = backupConfigFile.ReflectFrom(&backupConfig)
	if err != nil {
		logger.Error("reflect backup config failed: %s", err.Error())
		return err
	}

	//backupConfigPath := c.backupConfigPath[port]
	err = backupConfigFile.SaveTo(c.backupConfigPath)
	if err != nil {
		logger.Error(
			"write backup config to %s failed: %s",
			c.backupConfigPath, err.Error(),
		)
		return err
	}

	c.statusReportPath = filepath.Join(
		backupConfig.Public.StatusReportPath,
		fmt.Sprintf("dbareport_status_%d.log", c.Params.Port),
	)
	//}

	return nil
}

func (c *Component) ActuatorWorkDir() string {
	executable, _ := os.Executable()
	return filepath.Dir(executable)
}

// killLegacyBackupMargin 判定残留连接的时间余量
// 连接存活时间 <= (本次任务已运行时长 + 余量) 的，认为是与本次任务并发的备份，不杀
const killLegacyBackupMargin = time.Second

// KillLegacyBackup
// 尽力而为尝试去结束残留的备份连接
// 只结束早于本次任务启动的连接，避免误杀同秒并发启动的备份任务
func (c *Component) KillLegacyBackup() error {
	re := regexp.MustCompile(fmt.Sprintf(`dbbackup dumpbackup .*%d\..*\.ini`, c.Params.Port))
	systemProcs, err := process.Processes()
	if err != nil {
		logger.Error("get process list failed: %s", err.Error())
		return err
	}
	for _, p := range systemProcs {
		cmdline, err := p.Cmdline()
		if err != nil {
			logger.Warn("get process %d cmdline failed: %s", p.Pid, err.Error())
			continue
		}
		if !re.MatchString(cmdline) {
			continue
		}

		if err := p.Kill(); err != nil {
			logger.Error("kill process %d failed: %s", p.Pid, err.Error())
			continue
		}
		logger.Info("kill process %d successfully", p.Pid)
	}

	defer func() {
		_ = c.db.Close
	}()

	mysqlProcessList, err := c.db.SelectProcesslist([]string{c.GeneralParam.RuntimeAccountParam.DbBackupUser})
	if err != nil {
		logger.Error("get process list failed: %s", err.Error())
		return err
	}

	logger.Info("backup process %v found", mysqlProcessList)
	if len(mysqlProcessList) == 0 {
		return nil
	}

	// 本次任务启动之后才建立的连接，属于并发中的备份任务，不是残留，不能杀
	connTimeThreshold := time.Since(c.now) + killLegacyBackupMargin
	for _, mp := range mysqlProcessList {
		if connTime, parseErr := strconv.Atoi(mp.Time); parseErr == nil &&
			time.Duration(connTime)*time.Second <= connTimeThreshold {
			logger.Info(
				"skip kill %d: connection created after this task started (time %ss, threshold %s)",
				mp.ID, mp.Time, connTimeThreshold,
			)
			continue
		}
		_, err := c.db.Exec(`KILL ?`, mp.ID)
		if err != nil {
			logger.Error("kill %s failed: %s", mp.ID, err.Error())
			return err
		}
		logger.Info("kill %v successfully", mp)
	}

	return nil
}

// DoBackup run dbbackup as mysql root
// as dbbackup may need backup_client to upload files that credential may be only available in mysql user
func (c *Component) DoBackup() error {
	logDir := filepath.Join(c.ActuatorWorkDir(), "logs")
	if err := os.Chown(logDir, c.Params.backupUserUid, c.Params.backupUserGid); err != nil {
		logger.Error("chown %s to mysql failed: %s", logDir, err.Error())
	}
	cmdArgs := []string{c.tools.MustGet(tools.ToolDbbackupGo), "dumpbackup", "--config", c.backupConfigPath}
	cmdArgs = append(cmdArgs, "--log-dir", logDir)
	logger.Info("backup command: %s", strings.Join(cmdArgs, " "))

	_, errStr, err := cmutil.ExecCommandAsUser(
		false, "mysql", "",
		cmdArgs[0], cmdArgs[1:]...,
	)

	if err != nil {
		logger.Error("execute %s failed: %s, msg:%s", cmdArgs, err.Error(), errStr)
		return err
	}
	logger.Info("backup success with %s", c.backupConfigPath)
	return nil
}

func (c *Component) GenerateReport() (report *Report, indexFile string, err error) {
	report = &Report{}

	indexFileSearch := filepath.Join(c.backupDir, fmt.Sprintf("*%s_%d_*.index", c.Params.Host, c.Params.Port))
	if files, err := filepath.Glob(indexFileSearch); err != nil {
		return nil, indexFile, err
	} else {
		for _, f := range files {
			indexContent, err := os.ReadFile(f)
			if err != nil {
				return nil, indexFile, err
			}
			var result dbareport.IndexContent
			err = json.Unmarshal(indexContent, &result)
			if err != nil {
				logger.Error("unmarshal file %s failed: %s", f, err.Error())
				continue
				//return nil, err
			}
			if result.BillId == c.Params.BillId && c.Params.BillId != "" && c.Params.BackupId == result.BackupId {
				report.Result = &result
				indexFile = f
				break
			}
		}
	}
	if report.Result == nil {
		return nil, indexFile, errors.Errorf("backup index file not found for %d", c.backupPort)
	}
	// no need to check status file. it's deprecated
	return
}

func (c *Component) OutPut() error {
	report, _, err := c.GenerateReport()
	if err != nil {
		return err
	}

	err = components.PrintOutputCtx(report)
	if err != nil {
		logger.Error("output backup report failed: %s", err.Error())
		return err
	}
	return nil
}

func (c *Component) Example() interface{} {
	return Component{
		Params: &Param{
			Host:       "x.x.x.x",
			Port:       20000,
			BackupType: "logical",
			BackupGSD:  []string{"grant", "schema", "data"},
			//Regex:           "",
			BackupId:        "uuid",
			BillId:          "12234",
			CustomBackupDir: "backupDatabaseTable",
		},
	}
}

// OutPutForTBinlogDumper 增加为tbinlogdumper做库表备份的日志输出，保存流程上下文
func (c *Component) OutPutForTBinlogDumper() error {
	ret := make(map[string]interface{})
	report, indexFile, err := c.GenerateReport()
	if err != nil {
		return err
	}
	ret["report_result"] = report.Result
	//ret["report_status"] = report.Status
	ret["backup_dir"] = c.backupDir
	ret["backup_index"] = indexFile

	err = components.PrintOutputCtx(ret)
	if err != nil {
		logger.Error("output backup report failed: %s", err.Error())
		return err
	}
	return nil
}
