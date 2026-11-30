/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package mysqlcomm

import (
	"regexp"
	"strings"

	"github.com/pkg/errors"

	"dbm-services/common/go-pubpkg/cmutil"
)

// MysqlbinlogHasOpt return nil if option exists
func MysqlbinlogHasOpt(binlogCmd string, option string) error {
	outStr, errStr, err := cmutil.ExecCommand(false, "", binlogCmd, "--help")
	if err != nil {
		return err
	}
	if strings.Contains(errStr, "unknown option") {
		return errors.Errorf("mysqlbinlog %s has no option %s", binlogCmd, option)
	}
	if strings.Contains(outStr, option) {
		return nil
	}
	return errors.Errorf("check option error for %s %s", binlogCmd, option)
}

// MysqldumpHasOption check mysqldump has --xxx or not
func MysqldumpHasOption(bin string, option string) (bool, error) {
	// 注意 --help 要在后面
	// spider-4 的 mysqldump --xxx --help 报错 错误码返回 0 !!
	cmdStdout, cmdStderr, err := cmutil.ExecCommand(false, "", bin, option, "--help")
	out := cmdStderr + cmdStdout
	// unknown variable
	if strings.Contains(out, "unknown option") || strings.Contains(out, "unknown variable") {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return true, nil
}

// MysqlCliHasOption test mysql client has option or not
func MysqlCliHasOption(mysqlCmd string, option string) error {
	outStr, errStr, err := cmutil.ExecCommand(false, "", mysqlCmd, "--help")
	out := errStr + outStr
	if strings.Contains(out, "unknown option") || strings.Contains(out, "unknown variable") {
		return errors.Errorf("mysql %s has no option %s", mysqlCmd, option)
	}
	if err != nil {
		return errors.WithMessagef(err, errStr)
	}
	if strings.Contains(outStr, option) {
		return nil
	}
	return errors.Errorf("check option error for %s %s", mysqlCmd, option)
}

// MysqlCliVersion 获取 mysql 客户端版本号
// 兼容以下两种输出格式：
//  1. /usr/local/mysql/bin/mysql  Ver 8.0.30-txsql for Linux on x86_64 (20241001) ==> 8.0.30
//  2. /home/mysql/dba-toolkit/mysql  Ver 14.14 Distrib 5.7.20, for Linux (x86_64) using 6.2 ==> 5.7.20
//
// 解析失败返回空字符串
func MysqlCliVersion(mysqlCmd string) (string, error) {
	outStr, errStr, err := cmutil.ExecCommand(false, "", mysqlCmd, "--version")
	if err != nil {
		return "", errors.WithMessagef(err, errStr)
	}
	// 注意不能直接解析整行，因为命令路径里可能带数字
	// 优先取 Distrib 后面的发行版本号（5.7/5.6 等），否则回退到 Ver 后面的版本号
	versionRegs := []*regexp.Regexp{
		regexp.MustCompile(`Distrib\s+(\d+\.\d+\.\d+)`),
		regexp.MustCompile(`Ver\s+(\d+\.\d+\.\d+)`),
	}
	for _, verReg := range versionRegs {
		if res := verReg.FindStringSubmatch(outStr); len(res) == 2 {
			return res[1], nil
		}
	}
	return "", errors.Errorf("failed to parse mysql client version from: %s", outStr)
}

// MysqlAdminHasOption test mysqladmin has option or not
func MysqlAdminHasOption(mysqlCmd string, option string) (bool, error) {
	cmdStdout, cmdStderr, err := cmutil.ExecCommand(false, "", mysqlCmd, option, "--help")
	out := cmdStderr + cmdStdout
	//unknown option
	if strings.Contains(out, "unknown option") {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return true, nil
}

// GomysqlbinlogHasOption return nil if option exists
// example: ./gomysqlbinlog --skip-gtids 1 --help
func GomysqlbinlogHasOption(bin string, option ...string) (bool, error) {
	// --help 在前/后 无所谓
	cmdArgs := []string{bin, "--help"}
	cmdArgs = append(cmdArgs, option...)
	_, cmdStderr, err := cmutil.ExecCommand(false, "", cmdArgs[0], cmdArgs[1:]...)
	if err == nil {
		return true, nil
	}
	if strings.Contains(cmdStderr, "unknown flag") {
		return false, nil
	}
	return false, err
}
