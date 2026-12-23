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

// Package storage runs read-only queries against the dbha-v2 HA storage MySQL.
package storage

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	"dbm-services/common/dbha-v2/internal/cli/config"
	"dbm-services/common/dbha-v2/pkg/hanet"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"

	"gorm.io/gorm"
	gormlogger "gorm.io/gorm/logger"
)

// TxRunner runs fn inside a read-only transaction bound to ctx.
type TxRunner func(ctx context.Context, fn func(tx *gorm.DB) error) error

// Store executes read-only queries. Every query runs in its own short read-only
// transaction with the configured timeout.
type Store struct {
	db      *gorm.DB
	timeout time.Duration
	runTx   TxRunner
	close   func()
}

// Open connects to the HA storage database and verifies connectivity.
func Open(ctx context.Context, cfg config.StorageConfig) (*Store, error) {
	endpoint, err := hanet.NewEndpoint(cfg.Endpoint)
	if err != nil {
		return nil, fmt.Errorf("invalid storage endpoint, errmsg: %s", err)
	}
	timezone := cfg.Timezone
	if timezone == "" {
		timezone = config.DefaultStorageTimezone
	}

	gdb, err := hamysql.NewGormDB(
		hamysql.OptionProto(endpoint.Proto),
		hamysql.OptionIP(endpoint.Host),
		hamysql.OptionPort(endpoint.Port),
		hamysql.OptionDBName(hamodel.DatabaseName),
		hamysql.OptionUser(cfg.User),
		hamysql.OptionPassword(cfg.Password),
		hamysql.OptionLoc(timezone),
		hamysql.OptionTimeout(cfg.Timeout),
	)
	if err != nil {
		return nil, fmt.Errorf("connect storage failed, errmsg: %s", hamysql.SanitizeConnectionError(err))
	}

	pingCtx, cancel := context.WithTimeout(ctx, cfg.Timeout)
	defer cancel()

	sqlDB, err := gdb.DB().DB()
	if err == nil {
		err = sqlDB.PingContext(pingCtx)
	}

	if err != nil {
		gdb.Close()
		return nil, fmt.Errorf("ping storage failed, errmsg: %s", hamysql.SanitizeConnectionError(err))
	}

	db := gdb.DB().Session(&gorm.Session{Logger: gormlogger.Default.LogMode(gormlogger.Silent)})

	return NewWithDB(db, cfg.Timeout, gdb.Close), nil
}

// NewWithDB wraps an existing gorm DB. onClose may be nil.
func NewWithDB(db *gorm.DB, timeout time.Duration, onClose func()) *Store {
	s := &Store{db: db, timeout: timeout, close: onClose}
	s.runTx = s.readOnlyTx

	return s
}

// SetTxRunner replaces the transaction runner; used by tests.
func (s *Store) SetTxRunner(r TxRunner) {
	s.runTx = r
}

// Close releases the database connections.
func (s *Store) Close() {
	if s.close != nil {
		s.close()
	}
}

func (s *Store) readOnlyTx(ctx context.Context, fn func(tx *gorm.DB) error) error {
	return s.db.WithContext(ctx).Transaction(fn, &sql.TxOptions{ReadOnly: true})
}

func (s *Store) query(ctx context.Context, fn func(tx *gorm.DB) error) error {
	qctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	if err := s.runTx(qctx, fn); err != nil {
		return fmt.Errorf("query storage failed, errmsg: %s", hamysql.SanitizeConnectionError(err))
	}

	return nil
}
