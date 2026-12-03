// TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
// Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
// Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
// You may obtain a copy of the License at https://opensource.org/licenses/MIT
// Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
// an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
// specific language governing permissions and limitations under the License.

package sinker

import (
	"context"
	"log/slog"
	"reflect"
	"strings"
	"time"

	"github.com/avast/retry-go/v4"
	"github.com/gogf/gf/v2/database/gdb"
	"github.com/gogf/gf/v2/util/gconv"
	sb "github.com/huandu/go-sqlbuilder"
	"github.com/pkg/errors"
	"github.com/samber/lo"
	"gorm.io/gorm"
	"gorm.io/gorm/schema"

	"dbm-services/common/db-event-consumer/pkg/base"
	"dbm-services/common/db-event-consumer/pkg/cst"
)

func NewMysqlRawWriter(dsn *InstanceDsn) (*MysqlRawWriter, error) {
	if dsn == nil {
		return nil, errors.New("dsn is nil")
	}
	db, err := GetGoframeDB(dsn)
	if err != nil {
		return nil, err
	}
	dbForMigrate, err := GetGormDB(dsn)
	if err != nil {
		return nil, err
	}
	return &MysqlRawWriter{db: db, dbGorm: dbForMigrate, dsn: dsn}, nil
}

type MysqlRawWriter struct {
	dsn         *InstanceDsn
	dbGorm      *gorm.DB // for migrate
	db          gdb.DB
	session     *gdb.Model
	dbWithModel bool
	writeMode   string
	dbParseTime bool
}

func (w *MysqlRawWriter) Type() string {
	return "mysql_raw"
}

// MysqlInstanceInfo 未持有 dsn 时返回 nil
func (w *MysqlRawWriter) MysqlInstanceInfo() *base.MysqlInstanceInfo {
	return instanceInfoFromDsn(w.dsn)
}
func (w *MysqlRawWriter) AutoMigrate(m interface{}) error {
	slog.Info("MysqlRawWriter run common migrate for", slog.Any("model", m))
	err := w.dbGorm.Migrator().AutoMigrate(m)
	/*
		_ = func() error {
			db, _ := w.dbGorm.DB()
			return db.Close()
		}
	*/
	return err
}

// WriteBatch goframe 版本，支持 replace 语义
func (w *MysqlRawWriter) WriteBatch(table interface{}, models interface{}) error {
	var err error

	objs := models.([]map[string]interface{})
	if err = w.writeDbUsingMapWithSqlBuilderBatch(table, objs); err != nil {
		return errors.Wrap(err, "writeDbUsingMapWithSqlBuilderBatch failed")
	}
	return nil
}

func (w *MysqlRawWriter) WriteBatchWithGdb(table interface{}, models interface{}) error {
	var err error
	if !w.dbWithModel {
		w.session = w.db.Model(table)
		w.dbWithModel = true
	}
	if omitted, ok := table.(base.ModelFieldOmit); ok {
		w.session = w.db.Model(table).FieldsEx(omitted.OmitFields()).Data(models)
	} else {
		w.session = w.db.Model(table).Data(models)
	}
	if w.writeMode == cst.ModeUpsert || w.writeMode == cst.ModeReplace {
		_, err = w.session.Replace()
	} else if w.writeMode == cst.ModeInsertIgnore {
		_, err = w.session.InsertIgnore()
	} else {
		_, err = w.session.Insert()
	}
	return err
}

// WriteBatchWithSqlBuilder 把 struct 都转成 map 处理
func (w *MysqlRawWriter) WriteBatchWithSqlBuilder(table interface{}, models interface{}) error {
	var err error
	var objs []map[string]interface{}
	sliceValue := reflect.Indirect(reflect.ValueOf(models))
	if sliceValue.Kind() == reflect.Slice {
		canMap := false
		firstObj := sliceValue.Index(0)
		if firstObj.Kind() == reflect.Struct {
			canMap = true
		} else if firstObj.Kind() == reflect.Ptr && firstObj.Elem().Kind() == reflect.Struct {
			canMap = true
		}
		if canMap {
			for i := 0; i < sliceValue.Len(); i++ {
				obj := sliceValue.Index(i).Interface()
				m := gconv.Map(obj, gconv.MapOption{
					Tags: []string{"db"},
				})
				objs = append(objs, m)
			}
		} else {
			if err = gconv.Scan(models, &objs); err != nil {
				return errors.WithMessagef(err, "gconv.Scan failed for models %+v", models)
			}
		}
	} else {
		m := gconv.Map(models, gconv.MapOption{
			Tags: []string{"db"},
		})
		objs = append(objs, m)
	}

	// 换用 sql builder 处理
	if err = w.writeDbUsingMapWithSqlBuilderBatch(table, objs); err != nil {
		return err
	}

	return nil
}

// writeDbUsingMapWithSqlBuilderBatch use sql builder to generate sql from struct
func (w *MysqlRawWriter) writeDbUsingMapWithSqlBuilderBatch(table interface{}, objs []map[string]interface{}) error {
	t, ok := table.(schema.Tabler)
	if !ok {
		return errors.Errorf("Cannot find TableName() for table %v", table)
	}
	omittedKeys := []string{}
	if omitted, ok := table.(base.ModelFieldOmit); ok {
		omittedKeys = omitted.OmitFields()
	}

	builder := sb.NewInsertBuilder()
	if w.writeMode == cst.ModeUpsert || w.writeMode == cst.ModeReplace {
		builder.ReplaceInto(t.TableName())
	} else {
		builder.InsertIgnoreInto(t.TableName())
	}
	colNames := lo.Keys(objs[0])
	// 如果有需要忽略的字段，则从列名中去掉
	if len(omittedKeys) > 0 {
		colNames = lo.Without(colNames, omittedKeys...)
	}
	builder.Cols(colNames...)
	colValues := convertMapSliceToSliceSliceWithKeys(objs, colNames, w.dbParseTime)
	for _, vals := range colValues {
		builder.Values(vals...)
	}

	sqlStr, sqlArgs := builder.Build()
	sqlFull, err := sb.MySQL.Interpolate(sqlStr, sqlArgs)
	if err != nil {
		return err
	}
	// replace 容易产生死锁，加重试机制
	err = retry.Do(
		func() error {
			if _, execErr := w.DB().ExecContext(context.Background(), sqlFull); execErr != nil {
				if isDeadlockError(execErr) {
					slog.Warn("MysqlRawWriter deadlock detected, retrying",
						slog.Any("err", execErr), slog.String("table", t.TableName()))
					return execErr
				}
				// 非死锁错误，不重试
				return retry.Unrecoverable(execErr)
			}
			return nil
		},
		retry.Attempts(5),
		retry.Delay(100*time.Millisecond),
		retry.MaxDelay(2*time.Second),
		retry.DelayType(retry.BackOffDelay),
	)
	if err != nil {
		slog.Warn("MysqlRawWriter sqlbuilder", slog.Any("err", err), slog.Any("sql", sqlFull))
		return err
	}
	return nil
}

// writeDbUsingMapWithSqlBuilderOne use sql builder to generate sql from struct
// insert one by one
func (w *MysqlRawWriter) writeDbUsingMapWithSqlBuilderOne(table interface{}, objs []map[string]interface{}) error {
	t, ok := table.(schema.Tabler)
	if !ok {
		return errors.Errorf("Cannot find TableName() for table %v", table)
	}
	omittedKeys := []string{}
	if omitted, ok := table.(base.ModelFieldOmit); ok {
		omittedKeys = omitted.OmitFields()
	}
	omittedKeySet := lo.Keyify(omittedKeys)
	for _, obj := range objs {
		builder := sb.NewInsertBuilder()
		if w.writeMode == cst.ModeUpsert || w.writeMode == cst.ModeReplace {
			builder.ReplaceInto(t.TableName())
		} else {
			builder.InsertIgnoreInto(t.TableName())
		}

		var colNames []string
		var colValues []interface{}
		for colName, colValue := range obj {
			// 如果有需要忽略的字段，则跳过
			if _, ok := omittedKeySet[colName]; ok {
				continue
			}
			colNames = append(colNames, colName)
			if t, ok := colValue.(time.Time); ok && w.dbParseTime {
				colValues = append(colValues, t.UTC())
			} else {
				colValues = append(colValues, colValue)
			}
		}
		builder.Cols(colNames...)
		builder.Values(colValues...)

		sqlStr, sqlArgs := builder.Build()
		sqlFull, err := sb.MySQL.Interpolate(sqlStr, sqlArgs)
		if err != nil {
			return err
		}
		err = retry.Do(
			func() error {
				if _, execErr := w.db.Exec(context.Background(), sqlFull); execErr != nil {
					if isDeadlockError(execErr) {
						slog.Warn("MysqlRawWriter deadlock detected in single insert, retrying",
							slog.Any("err", execErr), slog.String("table", t.TableName()))
						return execErr
					}
					return retry.Unrecoverable(execErr)
				}
				return nil
			},
			retry.Attempts(3),
			retry.Delay(100*time.Millisecond),
			retry.MaxDelay(1*time.Second),
			retry.DelayType(retry.BackOffDelay),
		)
		if err != nil {
			return err
		}
	}
	return nil
}
func (w *MysqlRawWriter) OnDuplicate(objs interface{}) error {
	return nil
}

func (w *MysqlRawWriter) SetWriteMode(mode string) {
	w.writeMode = mode
}
func (w *MysqlRawWriter) GetWriteMode() string {
	return w.writeMode
}

func (w *MysqlRawWriter) GormDB() *gorm.DB {
	return w.dbGorm
}
func (w *MysqlRawWriter) CloseGormDB() error {
	db, _ := w.dbGorm.DB()
	return db.Close()
}

func (w *MysqlRawWriter) DB() base.DbExec {
	db, _ := w.dbGorm.DB()
	return db
}

// isDeadlockError 判断是否为 MySQL 死锁错误（error code 1213）
func isDeadlockError(err error) bool {
	if err == nil {
		return false
	}
	errMsg := err.Error()
	return strings.Contains(errMsg, "1213") || strings.Contains(errMsg, "Deadlock found")
}

// convertMapSliceToSliceSliceWithKeys 将 []map[string]interface{} 转换为 [][]interface{}
// 使用指定的键顺序
func convertMapSliceToSliceSliceWithKeys(mapSlice []map[string]interface{}, keys []string, parseTime bool) [][]interface{} {
	if len(mapSlice) == 0 {
		return [][]interface{}{}
	}

	// 创建结果切片
	result := make([][]interface{}, len(mapSlice))

	// 每一行：按指定键顺序的值
	for i, m := range mapSlice {
		result[i] = make([]interface{}, len(keys))
		for j, key := range keys {
			if value, exists := m[key]; exists {
				if t, ok := value.(time.Time); ok && parseTime {
					result[i][j] = t.UTC() // 如果是时间类型，转换为 UTC 格式
				} else {
					result[i][j] = value
				}
			} else {
				result[i][j] = nil // 如果键不存在，使用 nil
			}
		}
	}

	return result
}
