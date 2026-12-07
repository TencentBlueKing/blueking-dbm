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

package sink

import (
	"errors"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
)

func TestBuildMySQLOptionsBinlogModes(t *testing.T) {
	t.Parallel()

	cfg := config.SinkConfig{
		User:     "u",
		Password: "p",
	}
	ep := &hanet.Endpoint{Host: "127.0.0.1", Port: 3306, Proto: "tcp"}

	serverOpts := buildMySQLOptions(cfg, ep, nil, time.Second, nil)
	serverDSN := dsnFromOptions(t, serverOpts)

	statementOpts := buildMySQLOptions(
		cfg, ep, nil, time.Second, binlogSessionVariables(binlogModeStatement),
	)
	statementDSN := dsnFromOptions(t, statementOpts)
	if !strings.Contains(statementDSN, "binlog_format=%27STATEMENT%27") {
		t.Fatalf("statement DSN missing session var: %s", statementDSN)
	}

	offOpts := buildMySQLOptions(cfg, ep, nil, time.Second, binlogSessionVariables(binlogModeOff))
	offDSN := dsnFromOptions(t, offOpts)
	if !strings.Contains(offDSN, "sql_log_bin=OFF") {
		t.Fatalf("off DSN missing session var: %s", offDSN)
	}

	if strings.Contains(serverDSN, "binlog_format=") || strings.Contains(serverDSN, "sql_log_bin=") {
		t.Fatalf("server mode DSN must not set session vars: %s", serverDSN)
	}
}

func TestNewMySqlClosesOpenedPoolsWhenLaterEndpointFails(t *testing.T) {
	prevLog := config.Cfg.Log
	config.Cfg.Log = config.LogConfig{
		Path:      filepath.Join(t.TempDir(), "receiver.log"),
		Level:     "info",
		FileCount: 1,
		FileSize:  1,
	}
	t.Cleanup(func() { config.Cfg.Log = prevLog })

	var opened atomic.Int32
	var closed atomic.Int32
	prevOpen := openMySQLDB
	openMySQLDB = func(opts ...hamysql.Option) (*hamysql.GormDB, error) {
		if opened.Add(1) > 1 {
			return nil, errors.New("dial failed")
		}
		return hamysql.WithGormDB(nil, func() { closed.Add(1) }), nil
	}
	t.Cleanup(func() { openMySQLDB = prevOpen })

	_, err := newMySql(config.SinkConfig{
		Endpoints:  "127.0.0.1:1;127.0.0.1:2",
		BinlogMode: binlogModeServer,
		User:       "u",
		Password:   "p",
	})
	if err == nil {
		t.Fatal("expected later endpoint failure")
	}
	if opened.Load() != 2 {
		t.Fatalf("expected two open attempts, got %d", opened.Load())
	}
	if closed.Load() != 1 {
		t.Fatalf("expected the first pool to be closed, closed: %d", closed.Load())
	}
}

func dsnFromOptions(t *testing.T, opts []hamysql.Option) string {
	t.Helper()
	dsn, err := hamysql.BuildDSNForTest(opts...)
	if err != nil {
		t.Fatalf("BuildDSNForTest failed, errmsg: %s", err)
	}
	return dsn
}
