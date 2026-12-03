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
	"time"

	"dbm-services/common/dbha-v2/tools/internal/dbhacli/adminclient"
)

const (
	defaultAdminHTTPAddr = "127.0.0.1:15060"
	defaultMySQLAddr     = "127.0.0.1:23406"
	defaultMySQLUser     = "sandbox"
	defaultMySQLPassword = "sandbox-secret"

	fixtureApp        = "1001"
	fixtureAppInt     = 1001
	fixtureCloudID    = 0
	fixtureIP         = "127.0.0.1"
	fixtureOtherIP    = "::1"
	fixturePort       = 3306
	fixtureSlavePort  = 3307
	fixtureOtherPort  = 13306
	fixtureSwID       = 101
	fixtureSwIDSecond = 102
	fixtureSwIDThird  = 103

	fixtureVersionA = "1.0.0"
	fixtureVersionB = "1.0.1"
	fixtureMachineA = "machine-a"
	fixtureMachineB = "machine-b"
	fixtureMachineC = "machine-c"
	fixtureMachineD = "machine-d"

	dbName = "dbha_data"
)

type statusSeed struct {
	machineID   string
	bkCloudID   int
	dbIP        string
	dbPort      int
	harvestType string
	dbTypeName  string
	role        string
	probeJSON   string // JSON text; empty means NULL probe column
	hostJSON    string
	dataJSON    string
	reportTS    uint64
	updatedAt   time.Time
	deletedAt   any // time.Time or nil
}

type switchLogSeed struct {
	id          uint64
	switchID    string
	bkBizID     int
	bkCloudID   int
	dbIP        string
	dbPort      int
	clusterName string
	level       string
	content     string
	createdTime time.Time
}

type snapshotSeed struct {
	id           uint64
	switchID     string
	action       string
	status       string
	bkBizID      int
	startTime    time.Time
	finishedTime *time.Time
}

// fixtureBundle holds Admin JSON fixtures and the timestamps shared with MySQL seed.
type fixtureBundle struct {
	servers    adminclient.HaServerList
	queue      []adminclient.SwitchQueueItem
	logs       []adminclient.SwitchLogItem
	now        time.Time
	statusRows []statusSeed
	switchLogs []switchLogSeed
	snapshots  []snapshotSeed
}

func newFixtures(now time.Time) *fixtureBundle {
	f := &fixtureBundle{now: now.UTC()}
	f.servers = adminclient.HaServerList{
		Servers: []adminclient.HaServer{
			{Role: "admin", ID: "admin-1", IPs: []string{fixtureIP}, Uptime: "1h"},
			{Role: "analysis", ID: "analysis-1", IPs: []string{fixtureIP}, Uptime: "1h"},
			{Role: "receiver", ID: "receiver-1", IPs: []string{fixtureIP}, Uptime: "1h"},
		},
		IPs: []string{fixtureIP},
	}

	t1 := now.Add(-48 * time.Hour).UTC().Format(time.RFC3339)
	t2 := now.Add(-24 * time.Hour).UTC().Format(time.RFC3339)
	t3 := now.Add(-2 * time.Hour).UTC().Format(time.RFC3339)
	f.queue = []adminclient.SwitchQueueItem{
		{
			UID: fixtureSwIDThird, App: fixtureApp, Cluster: "c-latest", IP: fixtureIP, Port: fixturePort,
			DbRole: "master", Status: "success", SwitchStartTime: t3, SwitchFinishedTime: t3,
			SwitchResult: "ok",
		},
		{
			UID: fixtureSwIDSecond, App: fixtureApp, Cluster: "c-other", IP: fixtureOtherIP, Port: fixturePort,
			DbRole: "master", Status: "success", SwitchStartTime: t2, SwitchFinishedTime: t2,
			SwitchResult: "ok",
		},
		{
			UID: fixtureSwID, App: fixtureApp, Cluster: "c-pair", IP: fixtureIP, Port: fixturePort,
			DbRole: "master", Status: "success", SwitchStartTime: t1, SwitchFinishedTime: t1,
			SlaveIP: fixtureIP, SlavePort: fixtureSlavePort, SwitchResult: "ok",
		},
		{
			UID: fixtureSwID, App: fixtureApp, Cluster: "c-pair", IP: fixtureIP, Port: fixtureSlavePort,
			DbRole: "slave", Status: "success", SwitchStartTime: t1, SwitchFinishedTime: t1,
			SwitchResult: "ok",
		},
	}

	f.logs = []adminclient.SwitchLogItem{
		{UID: 1, SwID: fixtureSwID, App: fixtureApp, IP: fixtureIP, Port: fixturePort,
			Result: "ok", Datetime: t1, Comment: "step-1"},
		{UID: 2, SwID: fixtureSwID, App: fixtureApp, IP: fixtureIP, Port: fixturePort,
			Result: "ok", Datetime: t1, Comment: "step-2"},
	}

	f.seedStatus(now)
	f.seedSwitchLogs(now)
	f.seedSnapshots(now)
	return f
}

func (f *fixtureBundle) seedStatus(now time.Time) {
	fresh := now.UTC()
	old := now.Add(-3 * time.Hour).UTC()
	deleted := now.Add(-time.Hour).UTC()

	f.statusRows = []statusSeed{
		{
			machineID: fixtureMachineA, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixturePort,
			harvestType: "default", dbTypeName: "mysql", role: "backend",
			probeJSON: `{"version":"` + fixtureVersionA + `"}`, hostJSON: `{"cpu":1}`, dataJSON: `{"k":"v"}`,
			reportTS: uint64(fresh.Unix()), updatedAt: fresh,
		},
		{
			machineID: fixtureMachineA, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixturePort,
			harvestType: "heartbeat", dbTypeName: "mysql", role: "backend",
			probeJSON: `{"version":"` + fixtureVersionA + `"}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(fresh.Unix()), updatedAt: fresh,
		},
		{
			machineID: fixtureMachineA, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixturePort,
			harvestType: "repldelay", dbTypeName: "mysql", role: "backend",
			probeJSON: `{"version":"` + fixtureVersionA + `"}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(fresh.Unix()), updatedAt: fresh,
		},
		{
			machineID: fixtureMachineB, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixtureSlavePort,
			harvestType: "default", dbTypeName: "mysql", role: "backend",
			probeJSON: `{"version":"` + fixtureVersionB + `"}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(fresh.Unix()), updatedAt: fresh,
		},
		{
			machineID: fixtureMachineC, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixtureOtherPort,
			harvestType: "default", dbTypeName: "mysql", role: "backend",
			probeJSON: `{}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(old.Unix()), updatedAt: old,
		},
		{
			machineID: fixtureMachineD, bkCloudID: fixtureCloudID, dbIP: fixtureIP, dbPort: fixturePort,
			harvestType: "default", dbTypeName: "mysql", role: "backend",
			probeJSON: `{"version":"gone"}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(deleted.Unix()), updatedAt: deleted, deletedAt: deleted,
		},
		{
			machineID: fixtureMachineB, bkCloudID: 1, dbIP: fixtureIP, dbPort: fixturePort,
			harvestType: "default", dbTypeName: "redis", role: "redis_master",
			probeJSON: `{"version":"` + fixtureVersionB + `"}`, hostJSON: `{}`, dataJSON: `{}`,
			reportTS: uint64(fresh.Unix()), updatedAt: fresh,
		},
	}
}

func (f *fixtureBundle) seedSwitchLogs(now time.Time) {
	base := now.Add(-time.Hour).UTC()
	f.switchLogs = []switchLogSeed{
		{id: 10, switchID: "sw-a", bkBizID: fixtureAppInt, bkCloudID: fixtureCloudID,
			dbIP: fixtureIP, dbPort: fixturePort, clusterName: "c-pair", level: "info",
			content: "log-10", createdTime: base.Add(3 * time.Minute)},
		{id: 9, switchID: "sw-a", bkBizID: fixtureAppInt, bkCloudID: fixtureCloudID,
			dbIP: fixtureIP, dbPort: fixturePort, clusterName: "c-pair", level: "info",
			content: "log-9", createdTime: base.Add(2 * time.Minute)},
		{id: 8, switchID: "sw-a", bkBizID: fixtureAppInt, bkCloudID: fixtureCloudID,
			dbIP: fixtureIP, dbPort: fixturePort, clusterName: "c-pair", level: "warn",
			content: "log-8", createdTime: base.Add(time.Minute)},
		{id: 7, switchID: "sw-b", bkBizID: 2002, bkCloudID: 1,
			dbIP: fixtureIP, dbPort: fixturePort, clusterName: "c-other-biz", level: "info",
			content: "log-other-biz", createdTime: base},
	}
}

func (f *fixtureBundle) seedSnapshots(now time.Time) {
	start := now.Add(-30 * time.Minute).UTC()
	fin := now.Add(-25 * time.Minute).UTC()
	f.snapshots = []snapshotSeed{
		{id: 1, switchID: "snap-1", action: "post-switch", status: "success",
			bkBizID: fixtureAppInt, startTime: start, finishedTime: &fin},
		{id: 2, switchID: "snap-notify", action: "notify", status: "success",
			bkBizID: fixtureAppInt, startTime: start, finishedTime: &fin},
		{id: 3, switchID: "snap-2", action: "post-switch", status: "failed",
			bkBizID: fixtureAppInt, startTime: start, finishedTime: &fin},
	}
}
