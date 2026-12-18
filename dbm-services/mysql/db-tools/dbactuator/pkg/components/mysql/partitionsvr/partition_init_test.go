/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package partitionsvr

import (
	"strings"
	"testing"
)

func TestSplitPTInitStatementKeepsAlterAsOneArg(t *testing.T) {
	initStatement := `D=db1,t=tb1 --alter "partition by RANGE (TO_DAYS(dt)) ( partition p20260101 values less than (to_days('2026-01-02')))" --charset=utf8 --recursion-method=NONE --max-load Threads_running=80 --critical-load=Threads_running=100 --set-vars lock_wait_timeout=10,time_zone=+08:00 --print --execute `

	dsn, alter, flags, err := splitPTInitStatement(initStatement)
	if err != nil {
		t.Fatal(err)
	}
	if dsn != "D=db1,t=tb1" {
		t.Fatalf("dsn = %q", dsn)
	}
	if !strings.HasPrefix(alter, "partition by RANGE (TO_DAYS(dt))") {
		t.Fatalf("alter = %q", alter)
	}
	if strings.Contains(alter, `"`) {
		t.Fatalf("alter should not keep shell quotes: %q", alter)
	}

	args := buildPTOnlineSchemaChangeArgs("/tmp/pt-osc.cnf", "1.1.1.1", 3306, dsn, alter, flags)
	joined := strings.Join(args, " ")
	if strings.Contains(joined, "/bin/bash") || strings.Contains(joined, " -c ") {
		t.Fatalf("args still look like a shell command: %v", args)
	}
	if strings.Contains(joined, "p=s3cret") || strings.Contains(joined, "password") {
		t.Fatalf("args contain a password: %v", args)
	}

	alterIdx := -1
	for i, arg := range args {
		if arg == "--alter" {
			alterIdx = i
			break
		}
	}
	if alterIdx < 0 || alterIdx+1 >= len(args) || args[alterIdx+1] != alter {
		t.Fatalf("--alter is not a single argument: %v", args)
	}
	if args[0] != "F=/tmp/pt-osc.cnf,h=1.1.1.1,P=3306,D=db1,t=tb1" {
		t.Fatalf("dsn arg = %q", args[0])
	}
}

func TestSplitPTInitStatementRejectsShellString(t *testing.T) {
	_, _, _, err := splitPTInitStatement("alter table `db`.`tb` partition by RANGE (TO_DAYS(dt))")
	if err == nil {
		t.Fatal("expected error for a non-pt statement")
	}
}
