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
	"fmt"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/pkg/gerrors"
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

func TestNewMySqlUsesFirstValidEndpoint(t *testing.T) {
	useTempReceiverLog(t)

	cases := []struct {
		name string
		raw  string
		host string
		port int
	}{
		{name: "second ignored", raw: "127.0.0.1:3306;127.0.0.1:3307", host: "127.0.0.1", port: 3306},
		{name: "url path dropped", raw: "tcp://127.0.0.1:3306/db;127.0.0.1:3307", host: "127.0.0.1", port: 3306},
		{name: "trailing blank", raw: "127.0.0.1:3306;", host: "127.0.0.1", port: 3306},
		{name: "ipv6", raw: "[::1]:3306;[::1]:3307", host: "::1", port: 3306},
		{name: "skip invalid prefix", raw: "not-an-address;127.0.0.1:3307", host: "127.0.0.1", port: 3307},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			var opened atomic.Int32
			var dsn string
			prevOpen := openMySQLDB
			openMySQLDB = func(opts ...hamysql.Option) (*hamysql.GormDB, error) {
				opened.Add(1)
				built, err := hamysql.BuildDSNForTest(opts...)
				if err != nil {
					return nil, err
				}
				dsn = built
				return hamysql.WithGormDB(nil, nil), nil
			}
			t.Cleanup(func() { openMySQLDB = prevOpen })

			_, err := newMySql(config.SinkConfig{
				Endpoint:   tc.raw,
				BinlogMode: binlogModeServer,
				User:       "u",
				Password:   "p",
			})
			if IsSinkConfigError(err) {
				t.Fatalf("usable endpoint must not be a sink config error: %v", err)
			}
			if err != nil {
				t.Fatalf("new mysql failed, errmsg: %s", err)
			}
			if opened.Load() != 1 {
				t.Fatalf("open calls: got %d, want 1", opened.Load())
			}
			want := fmt.Sprintf("(%s:%d)", tc.host, tc.port)
			if !strings.Contains(dsn, want) {
				t.Fatalf("dialed dsn %q, want %s", dsn, want)
			}
		})
	}
}

func TestNewMySqlRejectsEndpointWithNoUsableAddress(t *testing.T) {
	for _, raw := range []string{"", ";;;", "not-an-address"} {
		t.Run(raw, func(t *testing.T) {
			var opened atomic.Int32
			prevOpen := openMySQLDB
			openMySQLDB = func(opts ...hamysql.Option) (*hamysql.GormDB, error) {
				opened.Add(1)
				return nil, errors.New("should not open")
			}
			t.Cleanup(func() { openMySQLDB = prevOpen })

			_, err := newMySql(config.SinkConfig{
				Endpoint:   raw,
				BinlogMode: binlogModeServer,
			})
			var ge *gerrors.Error
			if !errors.As(err, &ge) || !ge.HasCode(gerrors.InvalidUrl) {
				t.Fatalf("got %v, want InvalidUrl", err)
			}
			if IsSinkConfigError(err) {
				t.Fatalf("InvalidUrl must not be a sink config error: %v", err)
			}
			if opened.Load() != 0 {
				t.Fatalf("open calls: got %d, want 0", opened.Load())
			}
			if raw != "" && strings.Contains(err.Error(), raw) {
				t.Fatalf("error includes the raw endpoint: %s", err)
			}
		})
	}
}

func TestNewMySqlDialFailureDoesNotTryNextAddress(t *testing.T) {
	useTempReceiverLog(t)

	var opened atomic.Int32
	prevOpen := openMySQLDB
	openMySQLDB = func(opts ...hamysql.Option) (*hamysql.GormDB, error) {
		opened.Add(1)
		return nil, errors.New("dial failed")
	}
	t.Cleanup(func() { openMySQLDB = prevOpen })

	_, err := newMySql(config.SinkConfig{
		Endpoint:   "127.0.0.1:3306;127.0.0.1:3307",
		BinlogMode: binlogModeServer,
		User:       "u",
		Password:   "p",
	})
	if err == nil || IsSinkConfigError(err) {
		t.Fatalf("dial failure: %v", err)
	}
	if opened.Load() != 1 {
		t.Fatalf("open calls: got %d, want 1", opened.Load())
	}
}

func useTempReceiverLog(t *testing.T) {
	t.Helper()
	prevLog := config.Cfg.Log
	config.Cfg.Log = config.LogConfig{
		Path:      filepath.Join(t.TempDir(), "receiver.log"),
		Level:     "info",
		FileCount: 1,
		FileSize:  1,
	}
	t.Cleanup(func() { config.Cfg.Log = prevLog })
}

func dsnFromOptions(t *testing.T, opts []hamysql.Option) string {
	t.Helper()
	dsn, err := hamysql.BuildDSNForTest(opts...)
	if err != nil {
		t.Fatalf("BuildDSNForTest failed, errmsg: %s", err)
	}
	return dsn
}
