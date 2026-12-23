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

package workflow

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher"
	"dbm-services/common/dbha-v2/internal/analysis/switcher/snapshotlogger"
	"dbm-services/common/dbha-v2/internal/analysis/testutil"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/hamysql"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"
)

func setupMetadataAPIForTest(t *testing.T, serverURL string) {
	t.Helper()
	old := config.Cfg.Workflow.DbmApiMetadata
	config.Cfg.Workflow.DbmApiMetadata.Api = serverURL
	config.Cfg.Workflow.DbmApiMetadata.Token = "test-token"
	config.Cfg.Workflow.DbmApiMetadata.Timeout = time.Second
	t.Cleanup(func() {
		config.Cfg.Workflow.DbmApiMetadata = old
	})
}

func setupEnableSwitchingForTest(t *testing.T) {
	t.Helper()
	old := config.Cfg.Workflow.EnableSwitching
	config.Cfg.Workflow.EnableSwitching = true
	t.Cleanup(func() {
		config.Cfg.Workflow.EnableSwitching = old
	})
}

func setupEnableWhiteListForSwitchTest(t *testing.T) {
	t.Helper()
	old := config.Cfg.Workflow.EnableWhiteListForSwitch
	config.Cfg.Workflow.EnableWhiteListForSwitch = true
	t.Cleanup(func() {
		config.Cfg.Workflow.EnableWhiteListForSwitch = old
	})
}

func setupBlackWhiteListAPIForTest(t *testing.T, serverURL string) {
	t.Helper()
	old := config.Cfg.Workflow.Dbhav1ApiBlackWhitelistGet
	config.Cfg.Workflow.Dbhav1ApiBlackWhitelistGet.Api = serverURL
	config.Cfg.Workflow.Dbhav1ApiBlackWhitelistGet.Token = "test-token"
	config.Cfg.Workflow.Dbhav1ApiBlackWhitelistGet.Timeout = time.Second
	t.Cleanup(func() {
		config.Cfg.Workflow.Dbhav1ApiBlackWhitelistGet = old
	})
}

func newWorkflowForHandleFailureGroupTests(t *testing.T, dbmClient *dbm.Client) *Workflow {
	t.Helper()
	td := testutil.NewTestDbhaData(t)
	return &Workflow{
		hadata:        td.DbhaData,
		alarm:         NewAlarmNotifier(),
		dbmSync:       &Synchronizer{cli: dbmClient, db: hamysql.WithGormDB(td.GormDB, nil)},
		windowMgr:     NewBizWindowManager(10*time.Second, 30*time.Second, "test-service"),
		reportedCache: NewReportedInstanceCache(),
		switchExecutor: &SwitchExecutor{
			hadata: td.DbhaData,
			dbmSync: &Synchronizer{
				cli: dbmClient,
			},
			switchers: nil,
		},
	}
}

func buildSingleFailureGroup() *FailureGroup {
	return &FailureGroup{
		BkBizID:   100,
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{
			{
				BkCloudID: 1,
				IP:        "127.0.0.1",
				Port:      3306,
				BkBizID:   100,
				DbType:    haprobe.DbTypeMySql,
				EventName: haprobe.DbEventNameDetectFailure,
			},
		},
	}
}

func whitelistMeta(ip string, clusterID int, cluster string) *dbm.DbInstMetadata {
	return &dbm.DbInstMetadata{
		BkBizID:   100,
		BkCloudID: 1,
		IP:        ip,
		Port:      3306,
		ClusterID: clusterID,
		Cluster:   cluster,
		Status:    dbm.Available,
	}
}

func markGroupInflight(w *Workflow, group *FailureGroup) string {
	inst := group.Instances[0]
	key := inflightKeyOf(&inst)
	w.windowMgr.mu.Lock()
	w.windowMgr.inflight[key] = time.Now()
	w.windowMgr.mu.Unlock()
	return key
}

func inflightExists(w *Workflow, key string) bool {
	w.windowMgr.mu.RLock()
	defer w.windowMgr.mu.RUnlock()
	_, exists := w.windowMgr.inflight[key]
	return exists
}

func TestHandleFailureGroup_RequestNilReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	w := newWorkflowForHandleFailureGroupTests(t, nil)
	group := buildSingleFailureGroup()
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released when request is nil")
	}
	if logs.count("failed to query metadata from DBM", "127.0.0.1") != 1 {
		t.Fatal("query failure warn must include the requested ips")
	}
}

func TestHandleFailureGroup_RequestWithoutMetadataReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: dbm.Unavailable},
	})
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released when request has no metadata")
	}
	if logs.count("exclude failure instance from strategy matching", instanceKey(1, "127.0.0.1", 3306),
		"reason: metadata unavailable") != 1 {
		t.Fatal("an unavailable instance must be excluded instance by instance")
	}
	if logs.count("no instances for strategy matching after metadata classification") != 1 {
		t.Fatal("a group without usable metadata must stop after classification")
	}
}

func TestHandleFailureGroup_NoMatchedStrategyReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: dbm.Available},
	})
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released when strategy not matched")
	}
	if logs.count("the workflow triggers a generic alarm", "no matching strategy, execute notification only") != 1 {
		t.Fatal("unmatched instances must take the notify path")
	}
}

func TestHandleFailureGroup_NotifyStrategyReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: dbm.Available},
	})
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	testutil.InsertStrategies(t, w.hadata,
		&hamodel.DbSwitchingStrategy{
			Name:             "notify-strategy",
			BkBizID:          100,
			Status:           hamodel.StatusTypeEnabled,
			TriggerEventName: haprobe.DbEventNameDetectFailure,
			TriggerCount:     1,
			Priority:         1,
			Action:           hamodel.ActionTypeNotify,
			Scope:            hamodel.ActionScopeTypeHost,
		},
	)

	group := buildSingleFailureGroup()
	group.Instances[0].Count = 1
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released for notify action")
	}
	if logs.count("the workflow triggers a generic alarm", "strategy action is notify, execute notification") != 1 {
		t.Fatal("notify strategy must take the notify path")
	}
}

func TestHandleFailureGroup_SwitchStrategyReleasesInflightWithoutSwitcher(t *testing.T) {
	logs := installCaptureLogger(t)
	setupEnableSwitchingForTest(t)
	oldWhiteList := config.Cfg.Workflow.EnableWhiteListForSwitch
	config.Cfg.Workflow.EnableWhiteListForSwitch = false
	t.Cleanup(func() { config.Cfg.Workflow.EnableWhiteListForSwitch = oldWhiteList })

	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: dbm.Available},
	})
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})

	testutil.InsertStrategies(t, w.hadata,
		&hamodel.DbSwitchingStrategy{
			Name:             "switch-strategy",
			BkBizID:          100,
			Status:           hamodel.StatusTypeEnabled,
			TriggerEventName: haprobe.DbEventNameDetectFailure,
			TriggerCount:     1,
			Priority:         1,
			Action:           hamodel.ActionTypeSwitch,
			Scope:            hamodel.ActionScopeTypeHost,
		},
	)

	group := buildSingleFailureGroup()
	group.Instances[0].Count = 1
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released for switch action")
	}
	if logs.count("unknown database type") != 1 {
		t.Fatal("switch strategy without a registered switcher must reach TriggerSwitching")
	}
}

func TestHandleFailureGroup_UnknownActionReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: dbm.Available},
	})
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	testutil.InsertStrategies(t, w.hadata,
		&hamodel.DbSwitchingStrategy{
			Name:             "unknown-action",
			BkBizID:          100,
			Status:           hamodel.StatusTypeEnabled,
			TriggerEventName: haprobe.DbEventNameDetectFailure,
			TriggerCount:     1,
			Priority:         1,
			Action:           hamodel.ActionType("unknown"),
			Scope:            hamodel.ActionScopeTypeHost,
		},
	)

	group := buildSingleFailureGroup()
	group.Instances[0].Count = 1
	key := markGroupInflight(w, group)

	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("expected inflight mark released for unknown action")
	}
	if logs.count("trigger switching by strategyId") != 0 ||
		logs.count("the workflow triggers a generic alarm") != 0 {
		t.Fatal("unknown action must be ignored without switching or notifying")
	}
}

func TestMarkDoneAllReleasesAllKeys(t *testing.T) {
	w := &Workflow{windowMgr: NewBizWindowManager(10*time.Second, 30*time.Second, "test-service")}
	keys := []string{"1:::1:mysql", "1:localhost:mysql"}

	w.windowMgr.mu.Lock()
	for _, k := range keys {
		w.windowMgr.inflight[k] = time.Now()
	}
	w.windowMgr.mu.Unlock()

	w.markDoneAll(keys)

	for _, k := range keys {
		if inflightExists(w, k) {
			t.Fatalf("expected key %s released", k)
		}
	}
}

func TestFilterWhitelistedInstances_NoWhitelistNotifiesAll(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 returns an empty whitelist
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, nil)
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "test-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// whitelist is empty: no instance is authorised to switch, all are notified
	if len(req.InstData) != 0 {
		t.Fatalf("expected 0 instances remaining (no whitelist, all notified), got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_WhitelistedInstanceKept(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 whitelist contains cluster 200
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, []*dbm.Dbhav1BlackWhiteListItem{
		{
			BkBizID:       100,
			ClusterID:     200,
			ClusterName:   "test-cluster",
			SwitchVersion: string(hamodel.SwitchVersionV2),
			Status:        string(hamodel.StatusTypeEnabled),
		},
	})
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "test-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// whitelisted instance is kept for switching
	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining (whitelisted, kept for switching), got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_PartialWhitelisted(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 whitelist contains only cluster 200
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, []*dbm.Dbhav1BlackWhiteListItem{
		{
			BkBizID:       100,
			ClusterID:     200,
			ClusterName:   "whitelisted-cluster",
			SwitchVersion: string(hamodel.SwitchVersionV2),
			Status:        string(hamodel.StatusTypeEnabled),
		},
	})
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "whitelisted-cluster"),
			whitelistMeta("::1", 300, "normal-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// only the instance whose cluster_name is on the whitelist is kept for switching;
	// the other instance is filtered out and notified
	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining, got %d", len(req.InstData))
	}
	if req.InstData[0].ClusterID != 200 {
		t.Fatalf("expected remaining instance clusterId=200, got %d", req.InstData[0].ClusterID)
	}
}

func TestFilterWhitelistedInstances_V1SwitchVersionNotWhitelisted(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 filters out v1 switch version, so the whitelist is empty
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, nil)
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "v1-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// whitelist is empty (v1 excluded): instance is treated as non-whitelisted, notify only
	if len(req.InstData) != 0 {
		t.Fatalf("expected 0 instances remaining (v1 excluded, whitelist empty, notify only), got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_DisabledWhitelistNotWhitelisted(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 filters out disabled entries, so the whitelist is empty
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, nil)
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "disabled-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// whitelist is empty (disabled excluded): instance is treated as non-whitelisted, notify only
	if len(req.InstData) != 0 {
		t.Fatalf(
			"expected 0 instances remaining (disabled excluded, whitelist empty, notify only), got %d",
			len(req.InstData),
		)
	}
}

func TestFilterWhitelistedInstances_WhiteListDisabledSkipsFiltering(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)
	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})

	// whitelist feature is disabled: filtering is skipped, all instances proceed to switching
	config.Cfg.Workflow.EnableWhiteListForSwitch = false

	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "test-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// whitelist disabled: req.InstData is unchanged, all instances proceed to switching
	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining (whitelist disabled, filtering skipped), got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_SwitchingDisabledSkipsFiltering(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)
	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})

	// switching is disabled: filtering is skipped, req.InstData is unchanged
	config.Cfg.Workflow.EnableSwitching = false

	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "test-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining (switching disabled), got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_MatchByClusterNameAfterRebuild(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// whitelist still has the pre-rebuild cluster_id; the instance carries the new id
	// and the same cluster_name (domain), which is how v1 matches.
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, []*dbm.Dbhav1BlackWhiteListItem{
		{
			BkBizID:       100,
			ClusterID:     200,
			ClusterName:   "rebuilt-cluster.db",
			SwitchVersion: string(hamodel.SwitchVersionV2),
			Status:        string(hamodel.StatusTypeEnabled),
		},
	})
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 999, "rebuilt-cluster.db"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining after cluster_id change, got %d", len(req.InstData))
	}
	if req.InstData[0].ClusterID != 999 {
		t.Fatalf("expected rebuilt clusterId=999, got %d", req.InstData[0].ClusterID)
	}
}

func TestFilterWhitelistedInstances_MatchByClusterNameIgnoresCloud(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// v1 matches by cluster_name only. A whitelist hit must still apply when the
	// instance lives in a different cloud than the failure group.
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, []*dbm.Dbhav1BlackWhiteListItem{
		{
			BkBizID:       100,
			ClusterID:     200,
			ClusterName:   "shared-name.db",
			SwitchVersion: string(hamodel.SwitchVersionV2),
			Status:        string(hamodel.StatusTypeEnabled),
		},
	})
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	meta := whitelistMeta("127.0.0.1", 200, "shared-name.db")
	meta.BkCloudID = 0
	req := &switcher.Request{
		DbType:   haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{meta},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	if len(req.InstData) != 1 {
		t.Fatalf("expected 1 instance remaining when matching by cluster_name only, got %d", len(req.InstData))
	}
}

func TestFilterWhitelistedInstances_NoneWhitelisted(t *testing.T) {
	setupEnableSwitchingForTest(t)
	setupEnableWhiteListForSwitchTest(t)

	// dbha-v1 whitelist contains cluster 999, which does not match the instance (cluster 200)
	server := testutil.NewDbhaV1BlackWhiteListTestServer(t, []*dbm.Dbhav1BlackWhiteListItem{
		{
			BkBizID:       100,
			ClusterID:     999,
			ClusterName:   "other-cluster",
			SwitchVersion: string(hamodel.SwitchVersionV2),
			Status:        string(hamodel.StatusTypeEnabled),
		},
	})
	setupBlackWhiteListAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	group := buildSingleFailureGroup()
	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			whitelistMeta("127.0.0.1", 200, "unmatched-cluster"),
		},
	}

	w.filterByWhitelistForSwitch(context.Background(), nil, group, req, nil)

	// no instance matches the whitelist: req.InstData is cleared,
	// and a notification alarm is sent for the non-whitelisted instance
	if len(req.InstData) != 0 {
		t.Fatalf("expected 0 instances remaining (none whitelisted), got %d", len(req.InstData))
	}
}

// ============================================================
// handleFailureGroup stale instance tests
// ============================================================

func staleTestGroup() *FailureGroup {
	return &FailureGroup{
		BkBizID:   100,
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{
			{
				BkCloudID: 1, IP: "127.0.0.1", Port: 3306, BkBizID: 100,
				DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
			},
			{
				BkCloudID: 1, IP: "127.0.0.1", Port: 3307, BkBizID: 100,
				DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
			},
			{
				BkCloudID: 1, IP: "127.0.0.2", Port: 3307, BkBizID: 100,
				DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
			},
		},
	}
}

func staleTestMetadata() []*dbm.DbInstMetadata {
	return []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3307, Status: dbm.Available, BkBizID: 100},
		{BkCloudID: 1, IP: "127.0.0.2", Port: 3307, Status: dbm.Running, BkBizID: 100},
	}
}

func TestHandleFailureGroup_StaleInstanceSyncAndRelease(t *testing.T) {
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, staleTestMetadata())
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	td := w.hadata
	if err := td.DB.DB().Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}

	group := staleTestGroup()
	key := markGroupInflight(w, group)
	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("stale host inflight key must be released before the next round")
	}
	if len(group.OriginMetadataSet) != len(staleTestMetadata()) {
		t.Fatalf("origin metadata set = %d, want %d", len(group.OriginMetadataSet), len(staleTestMetadata()))
	}

	var staleCnt, writtenCnt int64
	td.DB.DB().Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.1", 3306).Count(&staleCnt)
	td.DB.DB().Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.2", 3307).Count(&writtenCnt)
	if staleCnt != 0 || writtenCnt != 1 {
		t.Fatalf("stale rows = %d, written rows = %d, want 0 and 1", staleCnt, writtenCnt)
	}
}

// TestHandleFailureGroup_StaleRowRefreshedAfterQueryIsKept verifies that a stale row refreshed by
// the metadata sync after the DBM query is kept and logged.
func TestHandleFailureGroup_StaleRowRefreshedAfterQueryIsKept(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, staleTestMetadata())
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	staleRow := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running),
	}
	if err := w.hadata.DB.DB().Create(staleRow).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	refreshedAt := time.Now().Add(time.Hour)
	if err := w.hadata.DB.DB().Model(staleRow).
		UpdateColumn(hamodel.DbmMetadataFieldUpdatedAt, refreshedAt).Error; err != nil {
		t.Fatalf("failed to refresh stale row: %v", err)
	}

	group := staleTestGroup()
	key := markGroupInflight(w, group)
	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("stale host inflight key must be released before the next round")
	}
	var staleCnt int64
	w.hadata.DB.DB().Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.1", 3306).Count(&staleCnt)
	if staleCnt != 1 {
		t.Fatalf("stale rows = %d, want the refreshed row to be kept", staleCnt)
	}
	if logs.count("stale metadata row is not removed", instanceKey(1, "127.0.0.1", 3306)) != 1 {
		t.Fatal("expected one log for the stale row that was not removed")
	}
}

func TestHandleFailureGroup_SyncFailureStillReleasesInflight(t *testing.T) {
	logs := installCaptureLogger(t)
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, staleTestMetadata())
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	td := w.hadata
	if err := td.DB.DB().Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	testutil.CreateFailInsertTrigger(t, td.DB.DB())

	group := staleTestGroup()
	key := markGroupInflight(w, group)
	w.handleFailureGroup(context.Background(), group)

	if inflightExists(w, key) {
		t.Fatal("stale host inflight key must be released even when sync fails")
	}
	var staleCnt int64
	td.DB.DB().Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.1", 3306).Count(&staleCnt)
	if staleCnt != 1 {
		t.Fatalf("stale rows = %d, want 1 after rollback", staleCnt)
	}
	if logs.count("the workflow triggers a generic alarm", "transaction was rolled back",
		"will retry next round") != 1 {
		t.Fatal("stale instances must still raise an alarm when the sync fails")
	}
	if logs.count("the workflow triggers a generic alarm", "their cache rows are removed") != 0 {
		t.Fatal("a failed sync must not report removed cache rows")
	}
}

// blockingSwitcher keeps Switch running until unblock is called, so tests can inspect
// inflight marks while the failure group is still switching.
type blockingSwitcher struct {
	entered chan struct{}
	release chan struct{}
	reqs    chan *switcher.Request
	once    sync.Once
}

func newBlockingSwitcher() *blockingSwitcher {
	return &blockingSwitcher{
		entered: make(chan struct{}),
		release: make(chan struct{}),
		reqs:    make(chan *switcher.Request, 1),
	}
}

func (s *blockingSwitcher) DbTypeName() haprobe.DbType { return haprobe.DbTypeMySql }

func (s *blockingSwitcher) Switch(_ context.Context, req *switcher.Request) *switcher.Response {
	s.reqs <- req
	close(s.entered)
	<-s.release
	return &switcher.Response{}
}

func (s *blockingSwitcher) unblock() {
	s.once.Do(func() { close(s.release) })
}

func markAllGroupInflight(w *Workflow, group *FailureGroup) {
	w.windowMgr.mu.Lock()
	defer w.windowMgr.mu.Unlock()
	for i := range group.Instances {
		w.windowMgr.inflight[inflightKeyOf(&group.Instances[i])] = time.Now()
	}
}

func TestHandleFailureGroup_ReleasesStaleKeysWhileSwitching(t *testing.T) {
	logs := installCaptureLogger(t)
	setupEnableSwitchingForTest(t)
	oldWhiteList := config.Cfg.Workflow.EnableWhiteListForSwitch
	config.Cfg.Workflow.EnableWhiteListForSwitch = false
	t.Cleanup(func() { config.Cfg.Workflow.EnableWhiteListForSwitch = oldWhiteList })

	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, staleTestMetadata())
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	sw := newBlockingSwitcher()
	w.switchExecutor.switchers = map[haprobe.DbType]switcher.Switcher{haprobe.DbTypeMySql: sw}
	t.Cleanup(sw.unblock)

	testutil.InsertStrategies(t, w.hadata, &hamodel.DbSwitchingStrategy{
		Name:             "switch-strategy",
		BkBizID:          100,
		Status:           hamodel.StatusTypeEnabled,
		TriggerEventName: haprobe.DbEventNameDetectFailure,
		TriggerCount:     1,
		Priority:         1,
		Action:           hamodel.ActionTypeSwitch,
		Scope:            hamodel.ActionScopeTypeHost,
	})
	if err := w.hadata.DB.DB().Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}

	group := staleTestGroup()
	for i := range group.Instances {
		group.Instances[i].Count = 1
	}
	keyStale := inflightKeyOf(&group.Instances[0])
	keyOther := inflightKeyOf(&group.Instances[2])
	markAllGroupInflight(w, group)

	done := make(chan struct{})
	go func() {
		defer close(done)
		w.handleFailureGroup(context.Background(), group)
	}()

	select {
	case <-sw.entered:
	case <-time.After(5 * time.Second):
		t.Logf("captured logs: %v", logs.snapshot())
		t.Fatal("switch did not start")
	}

	var switchReq *switcher.Request
	select {
	case switchReq = <-sw.reqs:
	case <-time.After(time.Second):
		t.Fatal("switch request was not captured")
	}
	for _, meta := range switchReq.InstData {
		if meta.IP == "127.0.0.1" {
			t.Fatal("excluded stale host must not appear in the switch request")
		}
	}
	if inflightExists(w, keyStale) {
		t.Fatal("stale host inflight key must be released while switching")
	}
	if !inflightExists(w, keyOther) {
		t.Fatal("other host inflight key must be held until the final cleanup")
	}
	if logs.count("the workflow triggers a generic alarm", "stale failure instances") != 1 {
		t.Fatal("expected exactly one stale workflow alarm")
	}

	// A later pop round re-marks the stale host while this round is still switching.
	w.windowMgr.mu.Lock()
	w.windowMgr.inflight[keyStale] = time.Now()
	w.windowMgr.mu.Unlock()
	sw.unblock()
	<-done

	if !inflightExists(w, keyStale) {
		t.Fatal("final cleanup removed an inflight mark owned by a later round")
	}
	if inflightExists(w, keyOther) {
		t.Fatal("other host inflight key must be released by the final cleanup")
	}
}

// deferredTestGroup returns a group whose first instance sits on 127.0.0.9 and whose second
// instance on 127.0.0.2 enters strategy matching once DBM returns it.
func deferredTestGroup() *FailureGroup {
	inst := func(ip string, port int) FailureInstanceInfo {
		return FailureInstanceInfo{
			BkCloudID: 1, IP: ip, Port: port, BkBizID: 100, Count: 1,
			DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
		}
	}
	return &FailureGroup{
		BkBizID:   100,
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{inst("127.0.0.9", 3306), inst("127.0.0.2", 3307)},
	}
}

// TestHandleFailureGroup_DeferredInstancesAlarmWithoutCleanup verifies that an instance whose
// host has no available DBM metadata is left to the next round: its cache row is kept, an alarm
// is raised, and its inflight key is released while the other host is still switching.
func TestHandleFailureGroup_DeferredInstancesAlarmWithoutCleanup(t *testing.T) {
	cases := []struct {
		name      string
		metadatas []*dbm.DbInstMetadata
	}{
		{
			name: "host without any metadata",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.2", Port: 3307, Status: dbm.Running, BkBizID: 100},
			},
		},
		{
			name: "host with only unavailable metadata",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Unavailable, BkBizID: 100},
				{BkCloudID: 1, IP: "127.0.0.2", Port: 3307, Status: dbm.Running, BkBizID: 100},
			},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			logs := installCaptureLogger(t)
			setupEnableSwitchingForTest(t)
			oldWhiteList := config.Cfg.Workflow.EnableWhiteListForSwitch
			config.Cfg.Workflow.EnableWhiteListForSwitch = false
			t.Cleanup(func() { config.Cfg.Workflow.EnableWhiteListForSwitch = oldWhiteList })

			server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, tc.metadatas)
			setupMetadataAPIForTest(t, server.URL)

			w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
			sw := newBlockingSwitcher()
			w.switchExecutor.switchers = map[haprobe.DbType]switcher.Switcher{haprobe.DbTypeMySql: sw}
			testutil.InsertStrategies(t, w.hadata, &hamodel.DbSwitchingStrategy{
				Name:             "switch-strategy",
				BkBizID:          100,
				Status:           hamodel.StatusTypeEnabled,
				TriggerEventName: haprobe.DbEventNameDetectFailure,
				TriggerCount:     1,
				Priority:         1,
				Action:           hamodel.ActionTypeSwitch,
				Scope:            hamodel.ActionScopeTypeHost,
			})
			if err := w.hadata.DB.DB().Create(&hamodel.DbmMetadata{
				BkCloudID: 1, IP: "127.0.0.9", Port: 3306, Status: string(dbm.Running),
			}).Error; err != nil {
				t.Fatalf("failed to insert cache row: %v", err)
			}

			group := deferredTestGroup()
			keyDeferred := inflightKeyOf(&group.Instances[0])
			keySwitching := inflightKeyOf(&group.Instances[1])
			markAllGroupInflight(w, group)

			done := make(chan struct{})
			t.Cleanup(func() {
				sw.unblock()
				<-done
			})
			go func() {
				defer close(done)
				w.handleFailureGroup(context.Background(), group)
			}()
			select {
			case <-sw.entered:
			case <-time.After(5 * time.Second):
				t.Fatalf("switch did not start, logs: %v", logs.snapshot())
			}
			var switchReq *switcher.Request
			select {
			case switchReq = <-sw.reqs:
			case <-time.After(time.Second):
				t.Fatal("switch request was not captured")
			}
			for _, meta := range switchReq.InstData {
				if meta.IP == "127.0.0.9" {
					t.Fatal("deferred host must not appear in the switch request")
				}
			}
			if inflightExists(w, keyDeferred) {
				t.Fatal("deferred host inflight key must be released while switching")
			}
			if !inflightExists(w, keySwitching) {
				t.Fatal("switching host inflight key must be held until the final cleanup")
			}
			if logs.count("the workflow triggers a generic alarm", "cannot enter strategy matching for now",
				"inst:127.0.0.9:3306") != 1 {
				t.Fatal("expected exactly one alarm for the deferred instance")
			}
			if logs.count("the workflow triggers a generic alarm", "stale failure instances") != 0 {
				t.Fatal("deferred instances must not be reported as stale")
			}
			sw.unblock()
			<-done

			if inflightExists(w, keySwitching) {
				t.Fatal("switching host inflight key must be released by the final cleanup")
			}
			var rows int64
			w.hadata.DB.DB().Model(&hamodel.DbmMetadata{}).
				Where("ip = ? AND port = ?", "127.0.0.9", 3306).Count(&rows)
			if rows != 1 {
				t.Fatalf("cache rows of the deferred instance = %d, want 1", rows)
			}
		})
	}
}

// assertOriginMetadataSetJSON checks that a snapshot's origin metadata set matches the DBM response.
func assertOriginMetadataSetJSON(t *testing.T, body []byte) {
	t.Helper()
	var got []*dbm.DbInstMetadata
	if err := json.Unmarshal(body, &got); err != nil {
		t.Fatalf("failed to unmarshal origin metadata set: %v", err)
	}
	want := staleTestMetadata()
	if len(got) != len(want) {
		t.Fatalf("origin metadata set = %d records, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i].BkCloudID != want[i].BkCloudID || got[i].IP != want[i].IP ||
			got[i].Port != want[i].Port || got[i].Status != want[i].Status ||
			got[i].BkBizID != want[i].BkBizID {
			t.Fatalf("record %d = %+v, want %+v", i, got[i], want[i])
		}
	}
}

func TestMarshalSnapshotOriginMetadataSet(t *testing.T) {
	data := &snapshotlogger.SwitchingSnapshotData{
		DbSwitchingSnapshotLog: &hamodel.DbSwitchingSnapshotLog{},
	}
	group := &FailureGroup{OriginMetadataSet: staleTestMetadata()}
	marshalSnapshotOriginMetadataSet(data, group, nil)
	if len(data.StdSwitchingSnapshotData.OriginMetadataSetJSON) == 0 {
		t.Fatal("origin metadata set JSON must be written")
	}
	assertOriginMetadataSetJSON(t, data.StdSwitchingSnapshotData.OriginMetadataSetJSON)

	empty := &snapshotlogger.SwitchingSnapshotData{
		DbSwitchingSnapshotLog: &hamodel.DbSwitchingSnapshotLog{},
	}
	marshalSnapshotOriginMetadataSet(empty, &FailureGroup{}, nil)
	if len(empty.StdSwitchingSnapshotData.OriginMetadataSetJSON) != 0 {
		t.Fatal("nil origin metadata set must not be serialized")
	}
}

func TestStdSnapshotHandler_PreSwitchLogIncludesOriginMetadataSet(t *testing.T) {
	logs := &captureLogger{}
	handler := snapshotlogger.NewStdSnapshotHandler(logs)
	data := &snapshotlogger.SwitchingSnapshotData{
		DbSwitchingSnapshotLog: &hamodel.DbSwitchingSnapshotLog{},
	}
	marshalSnapshotOriginMetadataSet(data, &FailureGroup{OriginMetadataSet: staleTestMetadata()}, nil)
	if err := handler.PreSwitchLog(data); err != nil {
		t.Fatalf("PreSwitchLog failed: %v", err)
	}
	msgs := logs.snapshot()
	if len(msgs) != 1 {
		t.Fatalf("expected 1 snapshot log line, got %d", len(msgs))
	}
	parts := strings.Split(msgs[0], "\t")
	if len(parts) != 3 {
		t.Fatalf("unexpected snapshot log format: %q", msgs[0])
	}
	var payload snapshotlogger.StdSwitchingSnapshotData
	if err := json.Unmarshal([]byte(parts[2]), &payload); err != nil {
		t.Fatalf("failed to unmarshal snapshot payload: %v", err)
	}
	assertOriginMetadataSetJSON(t, payload.OriginMetadataSetJSON)
}

// recordingSwitcher records switch requests without blocking.
type recordingSwitcher struct {
	mu   sync.Mutex
	reqs []*switcher.Request
}

func (s *recordingSwitcher) DbTypeName() haprobe.DbType { return haprobe.DbTypeMySql }

func (s *recordingSwitcher) Switch(_ context.Context, req *switcher.Request) *switcher.Response {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.reqs = append(s.reqs, req)
	return &switcher.Response{}
}

func (s *recordingSwitcher) count() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.reqs)
}

// lastRequestContains reports whether the most recent switch request carries the given instance.
func (s *recordingSwitcher) lastRequestContains(ip string, port int) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.reqs) == 0 {
		return false
	}
	for _, meta := range s.reqs[len(s.reqs)-1].InstData {
		if meta.IP == ip && meta.Port == port {
			return true
		}
	}
	return false
}

func TestHandleFailureGroup_NextRoundSwitchesWithFreshMetadata(t *testing.T) {
	setupEnableSwitchingForTest(t)
	oldWhiteList := config.Cfg.Workflow.EnableWhiteListForSwitch
	config.Cfg.Workflow.EnableWhiteListForSwitch = false
	t.Cleanup(func() { config.Cfg.Workflow.EnableWhiteListForSwitch = oldWhiteList })

	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, staleTestMetadata())
	setupMetadataAPIForTest(t, server.URL)

	w := newWorkflowForHandleFailureGroupTests(t, &dbm.Client{})
	sw := &recordingSwitcher{}
	w.switchExecutor.switchers = map[haprobe.DbType]switcher.Switcher{haprobe.DbTypeMySql: sw}
	testutil.InsertStrategies(t, w.hadata, &hamodel.DbSwitchingStrategy{
		Name:             "switch-strategy",
		BkBizID:          100,
		Status:           hamodel.StatusTypeEnabled,
		TriggerEventName: haprobe.DbEventNameDetectFailure,
		TriggerCount:     1,
		Priority:         1,
		Action:           hamodel.ActionTypeSwitch,
		Scope:            hamodel.ActionScopeTypeHost,
	})
	if err := w.hadata.DB.DB().Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}

	first := staleTestGroup()
	for i := range first.Instances {
		first.Instances[i].Count = 1
	}
	w.handleFailureGroup(context.Background(), first)

	var staleCnt int64
	w.hadata.DB.DB().Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.1", 3306).Count(&staleCnt)
	if staleCnt != 0 {
		t.Fatal("stale row must be removed in the first round")
	}
	if sw.count() != 1 || sw.lastRequestContains("127.0.0.1", 3307) {
		t.Fatal("first round must switch only the non-stale host")
	}
	if inflightExists(w, inflightKeyOf(&first.Instances[0])) {
		t.Fatal("stale host inflight key must be released before the next scan")
	}

	// The next scan reads the refreshed row with the new port and pushes a fresh failure event.
	now := time.Now()
	fresh := FailureInstanceInfo{
		BkCloudID: 1, IP: "127.0.0.1", Port: 3307, BkBizID: 100, Count: 1,
		DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
	}
	if !w.windowMgr.Push(100, &fresh, now.Add(-11*time.Second)) {
		t.Fatal("next round push must not be blocked by an inflight mark from the first round")
	}
	entries := w.windowMgr.PopAndMarkStart(100, now)
	if len(entries) != 1 {
		t.Fatalf("expected 1 matured entry, got %d", len(entries))
	}
	second := &FailureGroup{
		BkBizID: 100, BkCloudID: 1, DbType: haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{entries[0].FailureInstanceInfo},
	}
	w.handleFailureGroup(context.Background(), second)
	if sw.count() != 2 || !sw.lastRequestContains("127.0.0.1", 3307) {
		t.Fatal("second round must switch the host using fresh metadata")
	}
}
