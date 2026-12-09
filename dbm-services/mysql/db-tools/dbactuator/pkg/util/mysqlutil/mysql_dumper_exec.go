/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysqlutil

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"regexp"
	"slices"
	"strings"

	"github.com/samber/lo"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/common/go-pubpkg/logger"
	"dbm-services/common/go-pubpkg/mysqlcomm"
	"dbm-services/mysql/db-tools/dbactuator/pkg/util/osutil"
)

var (
	dumpPwdWarningReg = regexp.MustCompile(`\[Warning\] Using a password on the command line interface can be insecure`)
	dumpMissingTblReg = regexp.MustCompile(`Couldn't find table:`)
)

// MySQLDumperTogetherExec 通过 exec.Command 直接传参执行 mysqldump，避免 bash 展开 $ 等特殊字符
type MySQLDumperTogetherExec struct {
	MySQLDumper
	OutputfileName string
	UseTMySQLDump  bool // 是否使用的是自研的 mysqldump
}

// Dump 将指定库表结构/数据导出到单个文件
func (m *MySQLDumperTogetherExec) Dump() (err error) {
	m.init()
	outputFile := path.Join(m.DumpDir, m.OutputfileName)
	errFile := path.Join(m.DumpDir, m.OutputfileName+".err")
	defer func() {
		if err != nil {
			errFileContext, e1 := osutil.ReadFileString(errFile)
			if e1 != nil {
				logger.Error("read errFile failed %s", e1.Error())
			}
			logger.Error("errFile:%s", errFileContext)
		}
	}()

	outFd, err := os.OpenFile(outputFile, os.O_TRUNC|os.O_CREATE|os.O_WRONLY, 0644)
	if err != nil {
		return fmt.Errorf("open output file failed %w", err)
	}
	errFd, err := os.OpenFile(errFile, os.O_TRUNC|os.O_CREATE|os.O_WRONLY, 0644)
	if err != nil {
		_ = outFd.Close()
		return fmt.Errorf("open err file failed %w", err)
	}

	var extraArgs []string
	if m.UseTMySQLDump {
		extraArgs = m.getTMySQLDumpArgs()
	}
	args := m.buildDumpArgs(m.DbNames, m.Tables, extraArgs...)
	logger.Info("mysqldump cmd:%s %s", m.DumpCmdFile, sanitizeDumpArgs(args))
	cmd := exec.Command(m.DumpCmdFile, args...)
	cmd.Stdout = outFd
	cmd.Stderr = errFd
	runErr := cmd.Run()
	closeOutErr := outFd.Close()
	_ = errFd.Close()
	if runErr != nil {
		return fmt.Errorf("execute %s %s get an error:%w", m.DumpCmdFile, sanitizeDumpArgs(args), runErr)
	}
	if closeOutErr != nil {
		return fmt.Errorf("close output file failed %w", closeOutErr)
	}
	if err = checkDumpComplete(outputFile); err != nil {
		logger.Error("checkDumpComplete failed %s", err.Error())
		return err
	}
	return nil
}

// MySQLDumperAppendExec 通过 exec.Command 直接传参并共享同一个 outFd 顺序导出多库表，
// 既避免 bash 变量展开，也彻底避免多 fd 偏移量互相覆盖。
type MySQLDumperAppendExec struct {
	MySQLDumper
	OutputfileName string
	DumpMap        map[string][]string
}

// Dump 按库表依次追加导出到同一个文件
func (m *MySQLDumperAppendExec) Dump() (err error) {
	outputFile := path.Join(m.DumpDir, m.OutputfileName)
	errFile := path.Join(m.DumpDir, m.OutputfileName+".err")
	outFd, err := os.OpenFile(outputFile, os.O_TRUNC|os.O_CREATE|os.O_WRONLY, 0644)
	if err != nil {
		return fmt.Errorf("open file failed %s", err.Error())
	}
	defer outFd.Close()

	errFd, err := os.OpenFile(errFile, os.O_TRUNC|os.O_CREATE|os.O_WRONLY, 0644)
	if err != nil {
		return fmt.Errorf("open err file failed %s", err.Error())
	}
	defer errFd.Close()

	defer func() {
		if err != nil && cmutil.FileExists(errFile) {
			errMsg, errx := osutil.ReadFileString(errFile)
			if errx != nil {
				logger.Error("read errFile failed %s", errx.Error())
			}
			logger.Error("errFile contenxt:%s", errMsg)
		}
	}()

	if _, err = outFd.WriteString("-- dump schema for dbm simulation\n"); err != nil {
		logger.Error("write file failed %s", err.Error())
		return err
	}

	inputdbs := m.DbNames
	for db, tables := range m.DumpMap {
		var realdbs []string
		if lo.IsNotEmpty(db) {
			// inputdbs 是实际存在的库，不在其中直接跳过，让错误在模拟执行中体现
			if !slices.Contains(inputdbs, db) {
				logger.Warn("db %s not in inputdbs %v", db, inputdbs)
				continue
			}
			realdbs = []string{db}
		} else {
			realdbs = inputdbs
		}
		uniqTables := lo.Uniq(tables)
		for _, realdb := range realdbs {
			if _, err = outFd.WriteString(
				fmt.Sprintf("CREATE DATABASE IF NOT EXISTS `%s`;\n USE `%s`;\n", realdb, realdb),
			); err != nil {
				return fmt.Errorf("write file failed %s", err.Error())
			}
			args := m.buildDumpArgs([]string{realdb}, uniqTables)
			logger.Info("mysqldump cmd:%s %s", m.DumpCmdFile, sanitizeDumpArgs(args))

			var roundErr bytes.Buffer
			cmd := exec.Command(m.DumpCmdFile, args...)
			cmd.Stdout = outFd
			cmd.Stderr = io.MultiWriter(errFd, &roundErr)
			if runErr := cmd.Run(); runErr != nil {
				if err = dumpIsOkBytes(roundErr.Bytes()); err == nil {
					continue
				}
				return fmt.Errorf(
					"execute %s %s get an error:%s,%w",
					m.DumpCmdFile, sanitizeDumpArgs(args), roundErr.String(), runErr,
				)
			}
			if err = checkDumpComplete(outputFile); err != nil {
				logger.Error("checkDumpComplete failed %s", err.Error())
				return err
			}
		}
	}
	return nil
}

// buildDumpArgs 构造直接传给 exec.Command 的 mysqldump 参数列表，语义与 getDumpCmd 保持一致
func (m *MySQLDumper) buildDumpArgs(dbs, tables []string, extraArgs ...string) []string {
	args := []string{
		"-h" + m.Ip,
		fmt.Sprintf("-P%d", m.Port),
		"-u" + m.DbBackupUser,
	}
	if m.DbBackupPwd != "" {
		args = append(args, "-p"+m.DbBackupPwd)
	}
	args = append(args,
		"--skip-opt",
		"--create-options",
		"--single-transaction",
		"--max-allowed-packet=1G",
		"-q",
		"--no-autocommit",
	)
	args = append(args, extraArgs...)

	switch {
	case m.DumpData && m.DumpSchema:
		args = append(args, "--hex-blob", "--create-options")
		if m.ExtendedInsert {
			args = append(args, "--extended-insert")
		}
	case m.DumpData:
		args = append(args, "--no-create-info", "--no-create-db", "--hex-blob")
		if m.ExtendedInsert {
			args = append(args, "--extended-insert")
		}
	case m.DumpSchema:
		args = append(args, "-d")
	case !m.DumpData && !m.DumpSchema:
		args = append(args, "--no-create-info", "--no-data", "--no-create-db")
	}

	if m.AddDropTable {
		args = append(args, "--add-drop-table")
	} else {
		args = append(args, "--skip-add-drop-table")
	}
	if m.NoCreateDb {
		args = append(args, "-n")
	}
	if m.NoCreateTb {
		args = append(args, "-t")
	}
	if m.DumpRoutine {
		args = append(args, "-R")
	}
	if m.DumpTrigger {
		args = append(args, "--triggers")
	} else {
		args = append(args, "--skip-triggers")
	}
	if m.DumpEvent {
		args = append(args, "--events")
	}
	if m.GtidPurgedOff {
		if ok, _ := mysqlcomm.MysqldumpHasOption(m.DumpCmdFile, "--set-gtid-purged"); ok {
			args = append(args, "--set-gtid-purged=OFF")
		}
	}
	if m.Quick {
		args = append(args, "--quick")
	}
	if m.Charset != "" {
		args = append(args, "--default-character-set="+m.Charset)
	}
	if m.Force {
		args = append(args, "-f")
	}
	if cmutil.IsNotEmpty(m.Where) {
		args = append(args, "--where="+m.Where)
	}

	if m.NoUseDbAndWirteCreateDb {
		args = append(args, dbs...)
	} else if len(dbs) > 0 {
		args = append(args, "--databases")
		args = append(args, dbs...)
	}

	if len(tables) > 0 && tables[0] != "*" {
		args = append(args, "--tables")
		args = append(args, tables...)
	}

	for _, igTb := range m.IgnoreTables {
		args = append(args, "--ignore-table="+igTb)
	}
	return args
}

func (m *MySQLDumper) getTMySQLDumpArgs() []string {
	return []string{
		"--ignore-show-create-table-error",
		"--skip-foreign-key-check",
		"--flush-wait-timeout=0",
		fmt.Sprintf("--max-concurrency=%d", m.maxConcurrency),
		fmt.Sprintf("--max-resource-use-percent=%d", m.maxResourceUsePercent),
	}
}

func sanitizeDumpArgs(args []string) string {
	masked := make([]string, len(args))
	for i, arg := range args {
		if strings.HasPrefix(arg, "-p") {
			masked[i] = "-pxxxx"
		} else {
			masked[i] = arg
		}
	}
	return strings.Join(masked, " ")
}

func dumpIsOkBytes(errBytes []byte) error {
	var lines []string
	for _, l := range strings.Split(string(errBytes), "\n") {
		l = strings.TrimSpace(l)
		if l != "" && !dumpMissingTblReg.MatchString(l) && !dumpPwdWarningReg.MatchString(l) {
			lines = append(lines, l)
		}
	}
	if len(lines) > 0 {
		return fmt.Errorf("%s", strings.Join(lines, "\n"))
	}
	return nil
}
