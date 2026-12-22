/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package config

import (
	"testing"
	"time"
)

func TestLoad_DbmApiTimeoutDefaults(t *testing.T) {
	resetCfgForLoadTest(t)

	path := writeTempAnalysisConfigWithWorkflowExtra(t, "")
	if err := Load(path); err != nil {
		t.Fatalf("Load failed, errmsg: %s", err)
	}

	cases := []struct {
		name string
		got  time.Duration
		want time.Duration
	}{
		{"dbmApiMetadata", Cfg.Workflow.DbmApiMetadata.Timeout, 10 * time.Second},
		{"dbmApiUpdateStatus", Cfg.Workflow.DbmApiUpdateStatus.Timeout, 10 * time.Second},
		{"dbmApiSetMachinesUnavailable", Cfg.Workflow.DbmApiSetMachinesUnavailable.Timeout, 10 * time.Second},
		{"dbmApiSwapMysqlRole", Cfg.Workflow.DbmApiSwapMysqlRole.Timeout, 30 * time.Second},
		{"dbmApiSwapTendisCluster", Cfg.Workflow.DbmApiSwapTendisCluster.Timeout, 30 * time.Second},
		{"dbmApiDomainGet", Cfg.Workflow.DbmApiDomainGet.Timeout, 30 * time.Second},
		{"dbmApiDomainDelete", Cfg.Workflow.DbmApiDomainDelete.Timeout, 30 * time.Second},
		{"dbmApiCLBDeregister", Cfg.Workflow.DbmApiCLBDeregister.Timeout, 30 * time.Second},
		{"dbmApiPolarisUnbind", Cfg.Workflow.DbmApiPolarisUnbind.Timeout, 30 * time.Second},
		{"dbmApiDumperSwitch", Cfg.Workflow.DbmApiDumperSwitch.Timeout, 10 * time.Second},
		{"dbmApiQueryRedisPassword", Cfg.Workflow.DbmApiQueryRedisPassword.Timeout, 10 * time.Second},
		{"dbhav1ApiBlackWhitelistGet", Cfg.Workflow.Dbhav1ApiBlackWhitelistGet.Timeout, 10 * time.Second},
	}

	for _, tc := range cases {
		if tc.got != tc.want {
			t.Errorf("%s timeout = %s, want %s", tc.name, tc.got, tc.want)
		}
	}
}

func TestLoad_DbmApiTimeoutOverridesAndNonPositiveFallback(t *testing.T) {
	resetCfgForLoadTest(t)

	extra := `  dbmApiMetadata:
    timeout: 7s
  dbmApiUpdateStatus:
    timeout: -1s
  dbmApiSwapMysqlRole:
    timeout: 45s
  dbmApiDomainGet:
    timeout: 0s
  dbmApiCLBDeregister:
    timeout: -5s
`
	path := writeTempAnalysisConfigWithWorkflowExtra(t, extra)
	if err := Load(path); err != nil {
		t.Fatalf("Load failed, errmsg: %s", err)
	}

	cases := []struct {
		name string
		got  time.Duration
		want time.Duration
	}{
		{"positive unified timeout preserved", Cfg.Workflow.DbmApiMetadata.Timeout, 7 * time.Second},
		{"non-positive unified timeout fallback", Cfg.Workflow.DbmApiUpdateStatus.Timeout, 10 * time.Second},
		{"positive long timeout preserved", Cfg.Workflow.DbmApiSwapMysqlRole.Timeout, 45 * time.Second},
		{"zero long timeout fallback", Cfg.Workflow.DbmApiDomainGet.Timeout, 30 * time.Second},
		{"negative long timeout fallback", Cfg.Workflow.DbmApiCLBDeregister.Timeout, 30 * time.Second},
	}

	for _, tc := range cases {
		if tc.got != tc.want {
			t.Errorf("%s: timeout = %s, want %s", tc.name, tc.got, tc.want)
		}
	}
}
