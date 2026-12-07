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
	"fmt"
	"sort"
	"strings"
	"time"

	"dbm-services/common/dbha-v2/internal/receiver/config"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	mysqldriver "github.com/go-sql-driver/mysql"
	"gorm.io/gorm"
)

const (
	mysqlErrBadDB              uint16 = 1049
	mysqlErrDBAccessDenied     uint16 = 1044
	mysqlErrAccessDeniedOnVar  uint16 = 1227
	mysqlErrUnknownSystemVar   uint16 = 1193
	mysqlErrVariableIsReadonly uint16 = 1238
	mysqlErrNoSuchTable        uint16 = 1146
	mysqlErrTableAccessDenied  uint16 = 1142
	repeatableReadIsolation           = "REPEATABLE-READ"
	uniqueIndexCountSQL               = "SELECT COUNT(DISTINCT INDEX_NAME) FROM information_schema.STATISTICS " +
		"WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND NON_UNIQUE = 0 AND INDEX_NAME <> 'PRIMARY'"
	groupReplicationOnlineSQL = "SELECT COUNT(*) FROM performance_schema.replication_group_members " +
		"WHERE MEMBER_STATE IN ('ONLINE', 'RECOVERING')"
)

type preflightExecFunc func(ctx context.Context, db *gorm.DB, sql string) error
type preflightQueryIntFunc func(ctx context.Context, db *gorm.DB, sql string, args ...any) (int, error)
type preflightQueryStringFunc func(ctx context.Context, db *gorm.DB, sql string) (string, error)

var (
	preflightExec        = defaultPreflightExec
	preflightQueryInt    = defaultPreflightQueryInt
	preflightQueryString = defaultPreflightQueryString
)

func defaultPreflightExec(ctx context.Context, db *gorm.DB, sql string) error {
	return db.WithContext(ctx).Exec(sql).Error
}

func defaultPreflightQueryInt(ctx context.Context, db *gorm.DB, sql string, args ...any) (int, error) {
	var value int
	err := db.WithContext(ctx).Raw(sql, args...).Scan(&value).Error
	return value, err
}

func defaultPreflightQueryString(ctx context.Context, db *gorm.DB, sql string) (string, error) {
	var value string
	err := db.WithContext(ctx).Raw(sql).Scan(&value).Error
	return value, err
}

func preflightEndpoint(
	cfg config.SinkConfig,
	epoint *hanet.Endpoint,
	gormLogger logger.Logger,
	timeout time.Duration,
	mode string,
	sessionVars map[string]string,
) error {
	opts := buildMySQLOptions(cfg, epoint, gormLogger, timeout, nil)
	opts = append(opts,
		hamysql.OptionTimeout(timeout),
		hamysql.OptionMaxOpenConns(1),
		hamysql.OptionMaxIdleConns(1),
	)
	db, err := hamysql.NewGormDBWithTimeout(opts...)
	if err != nil {
		return err
	}
	defer db.Close()

	ctx := context.Background()
	var cancel context.CancelFunc
	if timeout > 0 {
		ctx, cancel = context.WithTimeout(ctx, timeout)
		defer cancel()
	}

	return db.DB().WithContext(ctx).Connection(func(tx *gorm.DB) error {
		return runPreflightChecks(ctx, tx, epoint, mode, sessionVars)
	})
}

func runPreflightChecks(
	ctx context.Context,
	tx *gorm.DB,
	epoint *hanet.Endpoint,
	mode string,
	sessionVars map[string]string,
) error {
	if err := preflightSetSessionVars(ctx, tx, epoint, sessionVars); err != nil {
		return err
	}
	if err := preflightCheckGroupReplication(ctx, tx, epoint); err != nil {
		return err
	}
	if mode != binlogModeStatement {
		return nil
	}
	if err := preflightCheckIsolation(ctx, tx, epoint); err != nil {
		return err
	}
	return preflightCheckUniqueIndexes(ctx, tx, epoint)
}

func preflightSetSessionVars(
	ctx context.Context,
	tx *gorm.DB,
	epoint *hanet.Endpoint,
	sessionVars map[string]string,
) error {
	if len(sessionVars) == 0 {
		return nil
	}
	names := make([]string, 0, len(sessionVars))
	for name := range sessionVars {
		names = append(names, name)
	}
	sort.Strings(names)
	parts := make([]string, 0, len(names))
	for _, name := range names {
		parts = append(parts, name+" = "+sessionVars[name])
	}
	sql := "SET " + strings.Join(parts, ", ")
	err := preflightExec(ctx, tx, sql)
	if err == nil {
		return nil
	}
	if isSessionVarConfigError(err) {
		return wrapSinkConfigError(fmt.Errorf(
			"set session variables failed, ip: %s, port: %d, errmsg: %s",
			epoint.Host, epoint.Port, err,
		))
	}
	return fmt.Errorf(
		"set session variables failed, ip: %s, port: %d, errmsg: %s",
		epoint.Host, epoint.Port, err,
	)
}

func isSessionVarConfigError(err error) bool {
	var myErr *mysqldriver.MySQLError
	if !errors.As(err, &myErr) {
		return false
	}
	switch myErr.Number {
	case mysqlErrAccessDeniedOnVar, mysqlErrUnknownSystemVar, mysqlErrVariableIsReadonly:
		return true
	default:
		return false
	}
}

func preflightCheckIsolation(ctx context.Context, tx *gorm.DB, epoint *hanet.Endpoint) error {
	logBin, err := preflightQueryInt(ctx, tx, "SELECT @@log_bin")
	if err != nil {
		return fmt.Errorf(
			"query log_bin failed, ip: %s, port: %d, errmsg: %s",
			epoint.Host, epoint.Port, err,
		)
	}
	if logBin != 1 {
		return nil
	}

	isolation, err := preflightQueryString(ctx, tx, "SELECT @@SESSION.transaction_isolation")
	if err != nil {
		if !isUnknownSystemVariable(err) {
			return fmt.Errorf(
				"query transaction isolation failed, ip: %s, port: %d, errmsg: %s",
				epoint.Host, epoint.Port, err,
			)
		}
		isolation, err = preflightQueryString(ctx, tx, "SELECT @@SESSION.tx_isolation")
		if err != nil {
			return fmt.Errorf(
				"query transaction isolation failed, ip: %s, port: %d, errmsg: %s",
				epoint.Host, epoint.Port, err,
			)
		}
	}
	isolation = strings.TrimSpace(isolation)
	if !strings.EqualFold(isolation, repeatableReadIsolation) {
		return wrapSinkConfigError(fmt.Errorf(
			"statement binlog mode requires REPEATABLE-READ when log_bin=1, "+
				"ip: %s, port: %d, isolation: %s",
			epoint.Host, epoint.Port, isolation,
		))
	}
	return nil
}

func preflightCheckUniqueIndexes(ctx context.Context, tx *gorm.DB, epoint *hanet.Endpoint) error {
	count, err := preflightQueryInt(ctx, tx, uniqueIndexCountSQL, hamodel.DbhaDataStatusTableName)
	if err != nil {
		return fmt.Errorf(
			"query unique indexes failed, ip: %s, port: %d, errmsg: %s",
			epoint.Host, epoint.Port, err,
		)
	}
	if count > 0 {
		return wrapSinkConfigError(fmt.Errorf(
			"t_dbha_status has unique indexes besides PRIMARY, "+
				"ip: %s, port: %d, unique_index_count: %d; "+
				"drop them or set binlogMode to server",
			epoint.Host, epoint.Port, count,
		))
	}
	return nil
}

func preflightCheckGroupReplication(ctx context.Context, tx *gorm.DB, epoint *hanet.Endpoint) error {
	count, err := preflightQueryInt(ctx, tx, groupReplicationOnlineSQL)
	if err != nil {
		if isGroupReplicationSkipped(err) {
			logger.Warn(
				"group replication check skipped, ip: %s, port: %d, errmsg: %s",
				epoint.Host, epoint.Port, err,
			)
			return nil
		}
		return fmt.Errorf(
			"query group replication failed, ip: %s, port: %d, errmsg: %s",
			epoint.Host, epoint.Port, err,
		)
	}
	if count > 0 {
		return wrapSinkConfigError(fmt.Errorf(
			"group replication has ONLINE or RECOVERING members, "+
				"binlogMode statement/off is unsupported, "+
				"ip: %s, port: %d, online_members: %d",
			epoint.Host, epoint.Port, count,
		))
	}
	return nil
}

func isUnknownSystemVariable(err error) bool {
	var myErr *mysqldriver.MySQLError
	if !errors.As(err, &myErr) {
		return false
	}
	return myErr.Number == mysqlErrUnknownSystemVar
}

func isGroupReplicationSkipped(err error) bool {
	var myErr *mysqldriver.MySQLError
	if !errors.As(err, &myErr) {
		return false
	}
	switch myErr.Number {
	case mysqlErrNoSuchTable, mysqlErrTableAccessDenied, mysqlErrDBAccessDenied, mysqlErrBadDB:
		return true
	default:
		return false
	}
}
