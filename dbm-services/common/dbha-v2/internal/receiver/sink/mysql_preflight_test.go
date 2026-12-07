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
	"context"
	"errors"
	"strings"
	"testing"

	"dbm-services/common/dbha-v2/pkg/hanet"

	mysqldriver "github.com/go-sql-driver/mysql"
	"gorm.io/gorm"
)

func TestPreflightSetErrors(t *testing.T) {
	epoint := preflightLoopback()
	baseVars := statementSessionVars()

	t.Run("set 1227 is config error", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error {
				return &mysqldriver.MySQLError{Number: mysqlErrAccessDeniedOnVar, Message: "denied"}
			},
			nil,
			nil,
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if !IsSinkConfigError(err) {
			t.Fatalf("expected config error, got: %v", err)
		}
	})

	t.Run("set other error is plain", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error {
				return errors.New("connection reset")
			},
			nil,
			nil,
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if err == nil || IsSinkConfigError(err) {
			t.Fatalf("expected plain error, got: %v", err)
		}
	})

	t.Run("set 1193 and 1238 are config errors", func(t *testing.T) {
		for _, number := range []uint16{mysqlErrUnknownSystemVar, mysqlErrVariableIsReadonly} {
			number := number
			restore := stubPreflight(
				func(context.Context, *gorm.DB, string) error {
					return &mysqldriver.MySQLError{Number: number, Message: "bad var"}
				},
				nil,
				nil,
			)
			err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
			restore()
			if !IsSinkConfigError(err) {
				t.Fatalf("number %d: expected config error, got: %v", number, err)
			}
		}
	})
}

func TestPreflightIsolation(t *testing.T) {
	epoint := preflightLoopback()
	baseVars := statementSessionVars()

	t.Run("log_bin=1 READ-COMMITTED fails", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "log_bin") {
					return 1, nil
				}
				if strings.Contains(sql, "replication_group_members") {
					return 0, nil
				}
				if strings.Contains(sql, "STATISTICS") {
					return 0, nil
				}
				return 0, nil
			},
			func(_ context.Context, _ *gorm.DB, sql string) (string, error) {
				if strings.Contains(sql, "transaction_isolation") {
					return "READ-COMMITTED", nil
				}
				return "", errors.New("unexpected")
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if !IsSinkConfigError(err) {
			t.Fatalf("expected config error, got: %v", err)
		}
	})

	t.Run("log_bin=0 skips isolation", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "log_bin") {
					return 0, nil
				}
				return 0, nil
			},
			func(context.Context, *gorm.DB, string) (string, error) {
				t.Fatal("isolation must not be queried when log_bin=0")
				return "", nil
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if err != nil {
			t.Fatalf("unexpected error: %s", err)
		}
	})
}

func TestPreflightIsolationFallback(t *testing.T) {
	epoint := preflightLoopback()
	baseVars := statementSessionVars()

	t.Run("falls back to tx_isolation on 1193", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "log_bin") {
					return 1, nil
				}
				return 0, nil
			},
			func(_ context.Context, _ *gorm.DB, sql string) (string, error) {
				if strings.Contains(sql, "transaction_isolation") {
					return "", &mysqldriver.MySQLError{Number: mysqlErrUnknownSystemVar, Message: "unknown"}
				}
				if strings.Contains(sql, "tx_isolation") {
					return " REPEATABLE-READ ", nil
				}
				return "", errors.New("unexpected")
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if err != nil {
			t.Fatalf("unexpected error: %s", err)
		}
	})

	t.Run("isolation error other than 1193 does not fall back", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "log_bin") {
					return 1, nil
				}
				return 0, nil
			},
			func(_ context.Context, _ *gorm.DB, sql string) (string, error) {
				if strings.Contains(sql, "tx_isolation") {
					t.Fatal("tx_isolation must not be queried unless transaction_isolation returns 1193")
				}
				return "", errors.New("connection reset")
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if err == nil || IsSinkConfigError(err) {
			t.Fatalf("expected plain error, got: %v", err)
		}
	})
}

func TestPreflightGroupReplication(t *testing.T) {
	epoint := preflightLoopback()

	t.Run("group replication online fails", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "replication_group_members") {
					return 3, nil
				}
				return 0, nil
			},
			nil,
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeOff, offSessionVars())
		if !IsSinkConfigError(err) {
			t.Fatalf("expected config error, got: %v", err)
		}
	})

	t.Run("group replication absent schema passes", func(t *testing.T) {
		for _, number := range []uint16{
			mysqlErrNoSuchTable, mysqlErrTableAccessDenied, mysqlErrDBAccessDenied, mysqlErrBadDB,
		} {
			number := number
			restore := stubPreflight(
				func(context.Context, *gorm.DB, string) error { return nil },
				func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
					if strings.Contains(sql, "replication_group_members") {
						return 0, &mysqldriver.MySQLError{Number: number, Message: "missing"}
					}
					return 0, nil
				},
				nil,
			)
			err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeOff, offSessionVars())
			restore()
			if err != nil {
				t.Fatalf("number %d: unexpected error: %s", number, err)
			}
		}
	})

	t.Run("group replication network error is plain", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "replication_group_members") {
					return 0, errors.New("connection reset")
				}
				return 0, nil
			},
			nil,
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeOff, offSessionVars())
		if err == nil || IsSinkConfigError(err) {
			t.Fatalf("expected plain error, got: %v", err)
		}
	})
}

func TestPreflightUniqueIndexes(t *testing.T) {
	epoint := preflightLoopback()
	baseVars := statementSessionVars()

	t.Run("extra unique indexes fail in statement", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "STATISTICS") {
					return 1, nil
				}
				return 0, nil
			},
			func(_ context.Context, _ *gorm.DB, sql string) (string, error) {
				return "REPEATABLE-READ", nil
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeStatement, baseVars)
		if !IsSinkConfigError(err) {
			t.Fatalf("expected config error, got: %v", err)
		}
	})

	t.Run("off skips isolation and unique checks", func(t *testing.T) {
		restore := stubPreflight(
			func(context.Context, *gorm.DB, string) error { return nil },
			func(_ context.Context, _ *gorm.DB, sql string, _ ...any) (int, error) {
				if strings.Contains(sql, "log_bin") || strings.Contains(sql, "STATISTICS") {
					t.Fatalf("off mode must not run query: %s", sql)
				}
				return 0, nil
			},
			func(context.Context, *gorm.DB, string) (string, error) {
				t.Fatal("off mode must not query isolation")
				return "", nil
			},
		)
		defer restore()
		err := runPreflightChecks(context.Background(), &gorm.DB{}, epoint, binlogModeOff, offSessionVars())
		if err != nil {
			t.Fatalf("unexpected error: %s", err)
		}
	})
}

func preflightLoopback() *hanet.Endpoint {
	return &hanet.Endpoint{Host: "127.0.0.1", Port: 3306}
}

func statementSessionVars() map[string]string {
	return map[string]string{"binlog_format": "'STATEMENT'"}
}

func offSessionVars() map[string]string {
	return map[string]string{"sql_log_bin": "OFF"}
}

func stubPreflight(
	exec preflightExecFunc,
	queryInt preflightQueryIntFunc,
	queryString preflightQueryStringFunc,
) func() {
	oldExec, oldInt, oldString := preflightExec, preflightQueryInt, preflightQueryString
	if exec != nil {
		preflightExec = exec
	}
	if queryInt != nil {
		preflightQueryInt = queryInt
	}
	if queryString != nil {
		preflightQueryString = queryString
	}
	return func() {
		preflightExec = oldExec
		preflightQueryInt = oldInt
		preflightQueryString = oldString
	}
}
