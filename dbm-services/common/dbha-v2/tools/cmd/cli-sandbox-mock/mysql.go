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

package main

import (
	"context"
	"fmt"
	"log"
	"net"
	"sync"

	sqle "github.com/dolthub/go-mysql-server"
	"github.com/dolthub/go-mysql-server/memory"
	"github.com/dolthub/go-mysql-server/server"
	gsql "github.com/dolthub/go-mysql-server/sql"
	"github.com/dolthub/go-mysql-server/sql/types"
	"github.com/dolthub/vitess/go/vt/proto/query"
)

type mysqlSandbox struct {
	mu      sync.Mutex
	addr    string
	pro     *memory.DbProvider
	engine  *sqle.Engine
	srv     *server.Server
	running bool
}

func newMySQLSandbox(addr string, fx *fixtureBundle) (*mysqlSandbox, error) {
	pro, err := buildProvider(fx)
	if err != nil {
		return nil, err
	}
	return &mysqlSandbox{addr: addr, pro: pro, engine: sqle.NewDefault(pro)}, nil
}

func (m *mysqlSandbox) start() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.running {
		return nil
	}

	// Bind synchronously so a taken port fails start() instead of only logging in the goroutine.
	listener, err := net.Listen("tcp", m.addr)
	if err != nil {
		return fmt.Errorf("listen mysql mock failed, addr: %s, errmsg: %s", m.addr, err)
	}

	cfg := server.Config{Protocol: "tcp", Address: m.addr, Listener: listener}
	srv, err := server.NewServer(cfg, m.engine, gsql.NewContext, memory.NewSessionBuilder(m.pro), nil)
	if err != nil {
		_ = listener.Close()
		return fmt.Errorf("create mysql server failed, errmsg: %s", err)
	}
	m.srv = srv
	m.running = true
	go func() {
		if err := srv.Start(); err != nil {
			log.Printf("mysql server stopped, errmsg: %s", err)
		}
	}()
	log.Printf("mysql mock listening, addr: %s", m.addr)
	return nil
}

func (m *mysqlSandbox) stop() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if !m.running || m.srv == nil {
		return nil
	}
	err := m.srv.Close()
	m.srv = nil
	m.running = false
	log.Printf("mysql mock stopped, addr: %s", m.addr)
	return err
}

func (m *mysqlSandbox) reset(fx *fixtureBundle) error {
	if err := m.stop(); err != nil {
		return err
	}
	pro, err := buildProvider(fx)
	if err != nil {
		return err
	}
	m.mu.Lock()
	m.pro = pro
	m.engine = sqle.NewDefault(pro)
	m.mu.Unlock()
	return m.start()
}

func buildProvider(fx *fixtureBundle) (*memory.DbProvider, error) {
	db := memory.NewDatabase(dbName)
	db.BaseDatabase.EnablePrimaryKeyIndexes()
	pro := memory.NewDBProvider(db)
	session := memory.NewSession(gsql.NewBaseSession(), pro)
	ctx := gsql.NewContext(context.Background(), gsql.WithSession(session))
	ctx.SetCurrentDatabase(dbName)

	if err := createStatusTable(ctx, db, fx); err != nil {
		return nil, err
	}
	if err := createSwitchLogTable(ctx, db, fx); err != nil {
		return nil, err
	}
	if err := createSnapshotTable(ctx, db, fx); err != nil {
		return nil, err
	}
	return pro, nil
}

func createStatusTable(ctx *gsql.Context, db *memory.Database, fx *fixtureBundle) error {
	name := "t_dbha_status"
	dt := types.MustCreateDatetimeType(query.Type_DATETIME, 6)
	table := memory.NewTable(db, name, gsql.NewPrimaryKeySchema(gsql.Schema{
		{Name: "machine_id", Type: types.Text, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "bk_cloud_id", Type: types.Int32, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "db_ip", Type: types.Text, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "db_port", Type: types.Int32, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "harvest_type", Type: types.Text, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "agent_id", Type: types.Text, Nullable: true, Source: name},
		{Name: "db_type_name", Type: types.Text, Nullable: true, Source: name},
		{Name: "access_layer", Type: types.Text, Nullable: true, Source: name},
		{Name: "cluster_type", Type: types.Text, Nullable: true, Source: name},
		{Name: "machine_type", Type: types.Text, Nullable: true, Source: name},
		{Name: "instance_role", Type: types.Text, Nullable: true, Source: name},
		{Name: "report_timestamp", Type: types.Uint64, Nullable: false, Source: name},
		{Name: "probe", Type: types.JSON, Nullable: true, Source: name},
		{Name: "event", Type: types.JSON, Nullable: true, Source: name},
		{Name: "host", Type: types.JSON, Nullable: true, Source: name},
		{Name: "data", Type: types.JSON, Nullable: true, Source: name},
		{Name: "updated_at", Type: dt, Nullable: true, Source: name},
		{Name: "created_at", Type: dt, Nullable: true, Source: name},
		{Name: "deleted_at", Type: dt, Nullable: true, Source: name},
	}), db.GetForeignKeyCollection())
	db.AddTable(name, table)

	for _, row := range fx.statusRows {
		var probe any
		if row.probeJSON != "" {
			probe = types.MustJSON(row.probeJSON)
		}
		host := types.MustJSON(row.hostJSON)
		data := types.MustJSON(row.dataJSON)
		event := types.MustJSON(`[]`)
		if err := table.Insert(ctx, gsql.NewRow(
			row.machineID, int32(row.bkCloudID), row.dbIP, int32(row.dbPort), row.harvestType,
			"agent-1", row.dbTypeName, "storage", "tendbha", "backend", row.role,
			row.reportTS, probe, event, host, data, row.updatedAt, row.updatedAt, row.deletedAt,
		)); err != nil {
			return fmt.Errorf("insert status row failed, errmsg: %s", err)
		}
	}
	return nil
}

func createSwitchLogTable(ctx *gsql.Context, db *memory.Database, fx *fixtureBundle) error {
	name := "t_db_switching_log"
	dt := types.MustCreateDatetimeType(query.Type_DATETIME, 6)
	table := memory.NewTable(db, name, gsql.NewPrimaryKeySchema(gsql.Schema{
		{Name: "id", Type: types.Uint64, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "switch_id", Type: types.Text, Nullable: true, Source: name},
		{Name: "action_scope", Type: types.Text, Nullable: true, Source: name},
		{Name: "bk_biz_id", Type: types.Int32, Nullable: false, Source: name},
		{Name: "bk_cloud_id", Type: types.Int32, Nullable: false, Source: name},
		{Name: "db_ip", Type: types.Text, Nullable: false, Source: name},
		{Name: "db_port", Type: types.Int32, Nullable: false, Source: name},
		{Name: "cluster_id", Type: types.Int32, Nullable: true, Source: name},
		{Name: "cluster_name", Type: types.Text, Nullable: true, Source: name},
		{Name: "db_type_name", Type: types.Text, Nullable: true, Source: name},
		{Name: "level", Type: types.Text, Nullable: true, Source: name},
		{Name: "content", Type: types.Text, Nullable: true, Source: name},
		{Name: "created_time", Type: dt, Nullable: true, Source: name},
	}), db.GetForeignKeyCollection())
	db.AddTable(name, table)

	for _, row := range fx.switchLogs {
		if err := table.Insert(ctx, gsql.NewRow(
			row.id, row.switchID, "cluster", int32(row.bkBizID), int32(row.bkCloudID),
			row.dbIP, int32(row.dbPort), int32(1), row.clusterName, "mysql", row.level, row.content,
			row.createdTime,
		)); err != nil {
			return fmt.Errorf("insert switching log failed, errmsg: %s", err)
		}
	}
	return nil
}

func createSnapshotTable(ctx *gsql.Context, db *memory.Database, fx *fixtureBundle) error {
	name := "t_db_switching_snapshot_log"
	dt := types.MustCreateDatetimeType(query.Type_DATETIME, 6)
	table := memory.NewTable(db, name, gsql.NewPrimaryKeySchema(gsql.Schema{
		{Name: "id", Type: types.Uint64, Nullable: false, Source: name, PrimaryKey: true},
		{Name: "switch_id", Type: types.Text, Nullable: true, Source: name},
		{Name: "db_type", Type: types.Text, Nullable: true, Source: name},
		{Name: "action_scope", Type: types.Text, Nullable: true, Source: name},
		{Name: "action", Type: types.Text, Nullable: true, Source: name},
		{Name: "bk_biz_id", Type: types.Int32, Nullable: false, Source: name},
		{Name: "bk_cloud_id", Type: types.Int32, Nullable: false, Source: name},
		{Name: "status", Type: types.Text, Nullable: true, Source: name},
		{Name: "start_time", Type: dt, Nullable: true, Source: name},
		{Name: "finished_time", Type: dt, Nullable: true, Source: name},
		{Name: "reason", Type: types.Text, Nullable: true, Source: name},
		{Name: "result", Type: types.Text, Nullable: true, Source: name},
	}), db.GetForeignKeyCollection())
	db.AddTable(name, table)

	for _, row := range fx.snapshots {
		var finished any
		if row.finishedTime != nil {
			finished = *row.finishedTime
		}
		if err := table.Insert(ctx, gsql.NewRow(
			row.id, row.switchID, "mysql", "cluster", row.action, int32(row.bkBizID), int32(fixtureCloudID),
			row.status, row.startTime, finished, "", "ok",
		)); err != nil {
			return fmt.Errorf("insert snapshot failed, errmsg: %s", err)
		}
	}
	return nil
}
