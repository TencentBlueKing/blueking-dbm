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
	"fmt"
	"net/http"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"dbm-services/common/dbha-v2/internal/analysis/config"
	"dbm-services/common/dbha-v2/internal/analysis/dbm"
	"dbm-services/common/dbha-v2/internal/analysis/switcher"
	"dbm-services/common/dbha-v2/internal/analysis/testutil"
	"dbm-services/common/dbha-v2/pkg/logger"
	"dbm-services/common/dbha-v2/pkg/storage/hamodel"
	"dbm-services/common/dbha-v2/pkg/storage/haprobe"

	"go.uber.org/zap"
)

// captureLogger collects log messages so tests can assert on warnings and alarms.
type captureLogger struct {
	mu   sync.Mutex
	msgs []string
}

func (l *captureLogger) OriginLogger() *zap.Logger        { return zap.NewNop() }
func (l *captureLogger) Debug(string, ...any)             {}
func (l *captureLogger) Fatal(string, ...any)             {}
func (l *captureLogger) Info(format string, args ...any)  { l.add(format, args...) }
func (l *captureLogger) Warn(format string, args ...any)  { l.add(format, args...) }
func (l *captureLogger) Error(format string, args ...any) { l.add(format, args...) }

func (l *captureLogger) add(format string, args ...any) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.msgs = append(l.msgs, fmt.Sprintf(format, args...))
}

// count returns the number of messages containing all the given substrings.
func (l *captureLogger) count(substrs ...string) int {
	l.mu.Lock()
	defer l.mu.Unlock()
	n := 0
	for _, msg := range l.msgs {
		matched := true
		for _, sub := range substrs {
			if !strings.Contains(msg, sub) {
				matched = false
				break
			}
		}
		if matched {
			n++
		}
	}
	return n
}

// snapshot returns a copy of the collected messages.
func (l *captureLogger) snapshot() []string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return append([]string(nil), l.msgs...)
}

func installCaptureLogger(t *testing.T) *captureLogger {
	t.Helper()
	old := logger.Log()
	l := &captureLogger{}
	logger.SetLogger(l)
	t.Cleanup(func() { logger.SetLogger(old) })
	return l
}

// ============================================================
// MatchStrategies table-driven tests
// ============================================================

// newTestSwitchExecutor creates a SwitchExecutor backed by SQLite in-memory database for testing.
func newTestSwitchExecutor(t *testing.T) (*SwitchExecutor, *testutil.TestDbhaData) {
	t.Helper()
	td := testutil.NewTestDbhaData(t)
	executor := &SwitchExecutor{hadata: td.DbhaData}
	return executor, td
}

// matchStrategiesCase describes a single MatchStrategies scenario: the strategies and instances
// fed in, plus the expected groups produced.
type matchStrategiesCase struct {
	name       string
	desc       string                         // what this scenario verifies
	strategies []*hamodel.DbSwitchingStrategy // strategies to match against
	instances  []FailureInstanceInfo          // failure instances to match
	wantGroups []wantGroup                    // expected groups, matched by strategy name (order-insensitive)
	// optional: strategy names in expected output order ("" = unmatched); nil skips the order check
	wantOrder []string
}

// wantGroup describes one expected failure group in the match result.
type wantGroup struct {
	strategyName string   // matched strategy name; "" means the nil-strategy (unmatched) group
	instances    []string // instance keys, order-insensitive
}

// strat builds an enabled strategy with the given core attributes.
func strat(name string, event haprobe.DbEventName, priority int, action hamodel.ActionType,
	bizID, trigger int, opts ...stratOpt) *hamodel.DbSwitchingStrategy {
	s := &hamodel.DbSwitchingStrategy{
		Name:             name,
		BkBizID:          bizID,
		Status:           hamodel.StatusTypeEnabled,
		TriggerEventName: event,
		TriggerCount:     trigger,
		Priority:         priority,
		Action:           action,
	}
	for _, o := range opts {
		o(s)
	}
	return s
}

type stratOpt func(*hamodel.DbSwitchingStrategy)

// disabledStrategy marks a strategy as disabled.
func disabledStrategy() stratOpt {
	return func(s *hamodel.DbSwitchingStrategy) { s.Status = hamodel.StatusTypeDisabled }
}

// withReason sets the event reason so that strategies for the same business and event
// can coexist under the idx_biz_event_reason unique index.
func withReason(reason haprobe.DbEventNameReason) stratOpt {
	return func(s *hamodel.DbSwitchingStrategy) { s.TriggerEventNameReason = reason }
}

// globalStrat builds one of the default global strategies (BkBizID=0, switch, priority 9999).
func globalStrat(event haprobe.DbEventName) *hamodel.DbSwitchingStrategy {
	return strat(event.String(), event, 9999, hamodel.ActionTypeSwitch, 0, 1)
}

// withGlobals returns the five default global strategies plus the given extra strategies.
func withGlobals(extras ...*hamodel.DbSwitchingStrategy) []*hamodel.DbSwitchingStrategy {
	base := []*hamodel.DbSwitchingStrategy{
		globalStrat(haprobe.DbEventNameDoubleCheckSshFailureV1),
		globalStrat(haprobe.DbEventNameSshAuthFailure),
		globalStrat(haprobe.DbEventNameSshTimeout),
		globalStrat(haprobe.DbEventNameDiskWriteFailure),
		globalStrat(haprobe.DbEventNameUptimeFailure),
	}
	return append(base, extras...)
}

// inst builds a failure instance with default BkCloudID=1, BkBizID=100 and Count=1.
func inst(ip string, port int, event haprobe.DbEventName, opts ...instOpt) FailureInstanceInfo {
	i := FailureInstanceInfo{
		BkBizID:   100,
		BkCloudID: 1,
		IP:        ip,
		Port:      port,
		EventName: event,
		Count:     1,
	}
	for _, o := range opts {
		o(&i)
	}
	return i
}

type instOpt func(*FailureInstanceInfo)

func withCount(c int) instOpt {
	return func(i *FailureInstanceInfo) { i.Count = c }
}

func withCluster(id int, typ haprobe.DbmMetadataClusterType) instOpt {
	return func(i *FailureInstanceInfo) { i.ClusterID = id; i.ClusterType = typ }
}

func withMachine(m haprobe.DbmMetadataMachineType) instOpt {
	return func(i *FailureInstanceInfo) { i.MachineType = m }
}

func withRole(r haprobe.DbmMetadataInstanceRole) instOpt {
	return func(i *FailureInstanceInfo) { i.InstanceRole = r }
}

func instKey(i FailureInstanceInfo) string {
	return fmt.Sprintf("%d:%s:%d", i.BkCloudID, i.IP, i.Port)
}

// runMatchStrategiesCase executes one scenario and asserts the result.
func runMatchStrategiesCase(t *testing.T, tc matchStrategiesCase) {
	t.Helper()
	executor, td := newTestSwitchExecutor(t)
	testutil.InsertStrategies(t, td.DbhaData, tc.strategies...)

	group := &FailureGroup{BkBizID: 100, Instances: tc.instances}
	result := executor.MatchStrategies(context.Background(), group)

	assertMatchResult(t, tc, result)
}

// assertMatchResult checks the no-duplicate-instance invariant across all groups and then verifies
// the scenario-specific expected groups declared in the case.
func assertMatchResult(t *testing.T, tc matchStrategiesCase, result *MatchResult) {
	t.Helper()

	if result == nil {
		if len(tc.wantGroups) != 0 {
			t.Fatalf("expected %d groups, got nil result", len(tc.wantGroups))
		}
		return
	}

	// invariant: an instance+event must not appear in more than one group. The same instance may
	// legitimately appear in different groups for different events, so the key includes the event.
	owner := make(map[string]string)
	for _, g := range result.Groups {
		name := "unmatched"
		if g.Strategy != nil {
			name = g.Strategy.Name
		}
		for _, in := range g.Instances {
			k := instanceEventKey(in.BkCloudID, in.IP, in.Port, in.EventName)
			if prev, ok := owner[k]; ok {
				t.Fatalf("invariant violated: instance+event %s appears in both group %q and %q", k, prev, name)
			}
			owner[k] = name
		}
	}

	// optional: verify the groups appear in the expected strategy order (unmatched group = "")
	if tc.wantOrder != nil {
		if len(result.Groups) != len(tc.wantOrder) {
			t.Fatalf("expected %d groups in order, got %d", len(tc.wantOrder), len(result.Groups))
		}
		for i, want := range tc.wantOrder {
			got := ""
			if result.Groups[i].Strategy != nil {
				got = result.Groups[i].Strategy.Name
			}
			if got != want {
				t.Errorf("group order mismatch at index %d: expected %q, got %q", i, want, got)
			}
		}
	}

	if len(result.Groups) != len(tc.wantGroups) {
		t.Fatalf("expected %d groups, got %d", len(tc.wantGroups), len(result.Groups))
	}

	// Match groups by strategy name (order-insensitive): each strategy produces at most one group
	// and the nil-strategy group is unique, so the strategy name identifies a group uniquely.
	used := make([]bool, len(result.Groups))
	for _, wg := range tc.wantGroups {
		found := -1
		for i, g := range result.Groups {
			if used[i] {
				continue
			}
			gotName := ""
			if g.Strategy != nil {
				gotName = g.Strategy.Name
			}
			if gotName == wg.strategyName {
				found = i
				break
			}
		}
		if found == -1 {
			t.Errorf("group with strategy %q not found", wg.strategyName)
			continue
		}
		used[found] = true

		gotKeys := make([]string, 0, len(result.Groups[found].Instances))
		for _, in := range result.Groups[found].Instances {
			gotKeys = append(gotKeys, instKey(in))
		}
		if !sameStringSet(gotKeys, wg.instances) {
			t.Errorf("group %q instances: expected %v, got %v", wg.strategyName, wg.instances, gotKeys)
		}
	}
}

func sameStringSet(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	m := make(map[string]int, len(a))
	for _, k := range a {
		m[k]++
	}
	for _, k := range b {
		if m[k] == 0 {
			return false
		}
		m[k]--
	}
	return true
}

func TestMatchStrategies_Normal(t *testing.T) {
	cases := []matchStrategiesCase{
		{
			name: "empty_group",
			desc: "empty group returns nil result",
		},
		{
			name: "no_strategies",
			desc: "no strategies exist, all instances go to the unmatched group",
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{""},
		},
		{
			name: "single_match",
			desc: "single strategy binds all matched instances",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("test-normal", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 2),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure, withCount(2)),
				inst("127.0.0.2", 3306, haprobe.DbEventNameDetectFailure, withCount(2)),
				inst("127.0.0.3", 3306, haprobe.DbEventNameDetectFailure, withCount(2)),
			},
			wantGroups: []wantGroup{
				{strategyName: "test-normal", instances: []string{
					"1:127.0.0.1:3306", "1:127.0.0.2:3306", "1:127.0.0.3:3306",
				}},
			},
			wantOrder: []string{"test-normal"},
		},
		{
			name: "below_threshold",
			desc: "matched instance count below TriggerCount forms no group",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("test-threshold", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 2),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{""},
		},
		{
			name: "trigger_zero_defaults_one",
			desc: "TriggerCount<=0 defaults to 1",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("test-zero-count", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 0),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "test-zero-count", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"test-zero-count"},
		},
		{
			name: "trigger_negative_defaults_one",
			desc: "negative TriggerCount defaults to 1",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("neg-count", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, -3),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "neg-count", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"neg-count"},
		},
		{
			name: "event_mismatch",
			desc: "instance event does not match strategy event, all go to unmatched",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("wrong-event", haprobe.DbEventNameProbeOffline, 1, hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{""},
		},
		{
			name: "disabled_ignored",
			desc: "disabled strategy is ignored",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("disabled-strategy", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 1,
					disabledStrategy()),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{""},
		},
		{
			name: "biz_prioritized",
			desc: "biz-level strategy takes priority over global strategy regardless of priority value",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("global-p1", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 0, 1),
				strat("biz-p3", haprobe.DbEventNameDetectFailure, 3, hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "biz-p3", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"biz-p3"},
		},
		{
			name: "count_partial_match",
			desc: "only instances whose count reaches the threshold are matched, the rest go to unmatched",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("count-normal", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 3),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure, withCount(1)),
				inst("127.0.0.2", 3306, haprobe.DbEventNameDetectFailure, withCount(3)),
				inst("127.0.0.3", 3306, haprobe.DbEventNameDetectFailure, withCount(5)),
			},
			wantGroups: []wantGroup{
				{strategyName: "count-normal", instances: []string{"1:127.0.0.2:3306", "1:127.0.0.3:3306"}},
				{strategyName: "", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"count-normal", ""},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			runMatchStrategiesCase(t, tc)
		})
	}
}

func TestMatchStrategies_Special(t *testing.T) {
	cases := []matchStrategiesCase{
		{
			name: "special_matched",
			desc: "special strategy binds the whole cluster when proxy and backend master both fail",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("test-special", haprobe.DbEventNameTendbhaProxyBackendFailure, 1,
					hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
				inst("127.0.0.2", 20000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeBackend),
					withRole(haprobe.MySQLStorageMaster)),
			},
			wantGroups: []wantGroup{
				{strategyName: "test-special", instances: []string{
					"1:127.0.0.1:10000", "1:127.0.0.2:20000",
				}},
			},
			wantOrder: []string{"test-special"},
		},
		{
			name: "special_below_threshold",
			desc: "special condition not met (no backend master) leaves instance unmatched",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("test-special-nope", haprobe.DbEventNameTendbhaProxyBackendFailure, 1,
					hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
			},
			wantGroups: []wantGroup{
				{strategyName: "", instances: []string{"1:127.0.0.1:10000"}},
			},
			wantOrder: []string{""},
		},
		{
			name: "normal_special_both",
			desc: "special (higher priority) grabs cluster instances first, normal binds the rest",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("normal-p2", haprobe.DbEventNameDetectFailure, 2, hamodel.ActionTypeSwitch, 100, 1),
				strat("special-p1", haprobe.DbEventNameTendbhaProxyBackendFailure, 1,
					hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
				inst("127.0.0.2", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
				inst("127.0.0.3", 20000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeBackend),
					withRole(haprobe.MySQLStorageMaster)),
			},
			wantGroups: []wantGroup{
				{strategyName: "special-p1", instances: []string{
					"1:127.0.0.2:10000", "1:127.0.0.3:20000",
				}},
				{strategyName: "normal-p2", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"special-p1", "normal-p2"},
		},
		{
			name: "proxy_backend_multi_cluster",
			desc: "multi-cluster: matched clusters bind whole cluster, unmatched cluster goes to nil group",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("special-proxy-backend", haprobe.DbEventNameTendbhaProxyBackendFailure, 1,
					hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				// cluster 10: satisfied (proxy + backend master + backend slave)
				inst("127.0.0.1", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
				inst("127.0.0.2", 20000, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeBackend),
					withRole(haprobe.MySQLStorageMaster)),
				inst("127.0.0.3", 20001, haprobe.DbEventNameDetectFailure,
					withCluster(10, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeBackend)),
				// cluster 11: satisfied (proxy + backend master)
				inst("127.0.0.4", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(11, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
				inst("127.0.0.5", 20000, haprobe.DbEventNameDetectFailure,
					withCluster(11, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeBackend),
					withRole(haprobe.MySQLStorageMaster)),
				// cluster 12: not satisfied (proxy only)
				inst("127.0.0.6", 10000, haprobe.DbEventNameDetectFailure,
					withCluster(12, haprobe.DbmMetadataClusterTypeTendbha),
					withMachine(haprobe.DbmMetadataMachineTypeProxy)),
			},
			wantGroups: []wantGroup{
				{strategyName: "special-proxy-backend", instances: []string{
					"1:127.0.0.1:10000", "1:127.0.0.2:20000", "1:127.0.0.3:20001",
					"1:127.0.0.4:10000", "1:127.0.0.5:20000",
				}},
				{strategyName: "", instances: []string{"1:127.0.0.6:10000"}},
			},
			wantOrder: []string{"special-proxy-backend", ""},
		},
		{
			name: "spider_remote_multi_cluster",
			desc: "spider-remote special: matched cluster binds whole cluster, unmatched cluster goes to nil group",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("special-spider-remote", haprobe.DbEventNameTendbclusterSpiderRemoteFailure, 1,
					hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				// cluster 20: satisfied (spider + remote master + remote slave)
				inst("127.0.0.7", 30000, haprobe.DbEventNameDetectFailure,
					withCluster(20, haprobe.DbmMetadataClusterTypeTendbCluster),
					withMachine(haprobe.DbmMetadataMachineTypeSpider)),
				inst("127.0.0.8", 40000, haprobe.DbEventNameDetectFailure,
					withCluster(20, haprobe.DbmMetadataClusterTypeTendbCluster),
					withMachine(haprobe.DbmMetadataMachineTypeRemote),
					withRole(haprobe.TenDBClusterStorageMaster)),
				inst("127.0.0.9", 40001, haprobe.DbEventNameDetectFailure,
					withCluster(20, haprobe.DbmMetadataClusterTypeTendbCluster),
					withMachine(haprobe.DbmMetadataMachineTypeRemote)),
				// cluster 21: not satisfied (spider only)
				inst("127.0.0.10", 30000, haprobe.DbEventNameDetectFailure,
					withCluster(21, haprobe.DbmMetadataClusterTypeTendbCluster),
					withMachine(haprobe.DbmMetadataMachineTypeSpider)),
			},
			wantGroups: []wantGroup{
				{strategyName: "special-spider-remote", instances: []string{
					"1:127.0.0.7:30000", "1:127.0.0.8:40000", "1:127.0.0.9:40001",
				}},
				{strategyName: "", instances: []string{"1:127.0.0.10:30000"}},
			},
			wantOrder: []string{"special-spider-remote", ""},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			runMatchStrategiesCase(t, tc)
		})
	}
}

func TestMatchStrategies_Multi(t *testing.T) {
	cases := []matchStrategiesCase{
		{
			name:       "global_strategies_diff_events",
			desc:       "all default global strategies match their own events independently",
			strategies: withGlobals(),
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDoubleCheckSshFailureV1),
				inst("127.0.0.2", 3306, haprobe.DbEventNameSshAuthFailure),
				inst("127.0.0.3", 3306, haprobe.DbEventNameSshTimeout),
				inst("127.0.0.4", 3306, haprobe.DbEventNameDiskWriteFailure),
				inst("127.0.0.5", 3306, haprobe.DbEventNameUptimeFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: haprobe.DbEventNameDoubleCheckSshFailureV1.String(), instances: []string{"1:127.0.0.1:3306"}},
				{strategyName: haprobe.DbEventNameSshAuthFailure.String(), instances: []string{"1:127.0.0.2:3306"}},
				{strategyName: haprobe.DbEventNameSshTimeout.String(), instances: []string{"1:127.0.0.3:3306"}},
				{strategyName: haprobe.DbEventNameDiskWriteFailure.String(), instances: []string{"1:127.0.0.4:3306"}},
				{strategyName: haprobe.DbEventNameUptimeFailure.String(), instances: []string{"1:127.0.0.5:3306"}},
			},
			wantOrder: []string{
				haprobe.DbEventNameDoubleCheckSshFailureV1.String(),
				haprobe.DbEventNameSshAuthFailure.String(),
				haprobe.DbEventNameSshTimeout.String(),
				haprobe.DbEventNameDiskWriteFailure.String(),
				haprobe.DbEventNameUptimeFailure.String(),
			},
		},
		{
			name: "custom_notify_over_global_switch",
			desc: "custom biz notify with higher priority wins over global switch (notify not overridden)",
			strategies: withGlobals(
				strat("custom-notify-ssh", haprobe.DbEventNameSshAuthFailure, 1, hamodel.ActionTypeNotify, 100, 1)),
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshAuthFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "custom-notify-ssh", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"custom-notify-ssh"},
		},
		{
			name: "custom_switch_over_global_switch",
			desc: "custom biz switch with higher priority wins over global switch (switch not overridden)",
			strategies: withGlobals(
				strat("custom-switch-ssh", haprobe.DbEventNameSshAuthFailure, 5, hamodel.ActionTypeSwitch, 100, 1)),
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshAuthFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "custom-switch-ssh", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"custom-switch-ssh"},
		},
		{
			name: "same_event_same_priority_switch_wins",
			desc: "same event same priority, switch beats notify",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("custom-switch-ssh", haprobe.DbEventNameSshAuthFailure, 1, hamodel.ActionTypeSwitch, 100, 1),
				strat("custom-notify-ssh", haprobe.DbEventNameSshAuthFailure, 1, hamodel.ActionTypeNotify, 100, 1,
					withReason(haprobe.DbEventNameReasonSSHAuthException)),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshAuthFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: "custom-switch-ssh", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"custom-switch-ssh"},
		},
		{
			name: "custom_notify_vs_custom_switch_diff_priority",
			desc: "notify with higher priority binds multiple instances; unmatched instances fall into nil group",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("custom-notify-ssh", haprobe.DbEventNameSshAuthFailure, 1, hamodel.ActionTypeNotify, 100, 1),
				strat("custom-switch-ssh", haprobe.DbEventNameSshAuthFailure, 2, hamodel.ActionTypeSwitch, 100, 1,
					withReason(haprobe.DbEventNameReasonSSHAuthException)),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshAuthFailure),
				inst("127.0.0.2", 3306, haprobe.DbEventNameSshAuthFailure),
				inst("127.0.0.3", 3306, haprobe.DbEventNameSshAuthFailure),
				inst("127.0.0.4", 3306, haprobe.DbEventNameDetectFailure),
				inst("127.0.0.5", 3306, haprobe.DbEventNameProbeOffline),
			},
			wantGroups: []wantGroup{
				{strategyName: "custom-notify-ssh", instances: []string{
					"1:127.0.0.1:3306", "1:127.0.0.2:3306", "1:127.0.0.3:3306",
				}},
				{strategyName: "", instances: []string{"1:127.0.0.4:3306", "1:127.0.0.5:3306"}},
			},
			wantOrder: []string{"custom-notify-ssh", ""},
		},
		{
			name: "global_switch_and_custom_notify_diff_event",
			desc: "global switch and custom notify with different events match independently",
			strategies: withGlobals(
				strat("custom-notify-detect", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeNotify, 100, 1)),
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshAuthFailure),
				inst("127.0.0.2", 3306, haprobe.DbEventNameDetectFailure),
			},
			wantGroups: []wantGroup{
				{strategyName: haprobe.DbEventNameSshAuthFailure.String(), instances: []string{"1:127.0.0.1:3306"}},
				{strategyName: "custom-notify-detect", instances: []string{"1:127.0.0.2:3306"}},
			},
			wantOrder: []string{"custom-notify-detect", haprobe.DbEventNameSshAuthFailure.String()},
		},
		{
			name: "same_instance_multi_event",
			desc: "same instance reporting different events is matched independently by each event strategy",
			strategies: []*hamodel.DbSwitchingStrategy{
				strat("detect-switch", haprobe.DbEventNameDetectFailure, 1, hamodel.ActionTypeSwitch, 100, 3),
				strat("ssh-switch", haprobe.DbEventNameSshTimeout, 2, hamodel.ActionTypeSwitch, 100, 1),
			},
			instances: []FailureInstanceInfo{
				inst("127.0.0.1", 3306, haprobe.DbEventNameDetectFailure, withCount(5)),
				inst("127.0.0.1", 3306, haprobe.DbEventNameSshTimeout, withCount(1)),
			},
			wantGroups: []wantGroup{
				{strategyName: "detect-switch", instances: []string{"1:127.0.0.1:3306"}},
				{strategyName: "ssh-switch", instances: []string{"1:127.0.0.1:3306"}},
			},
			wantOrder: []string{"detect-switch", "ssh-switch"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			runMatchStrategiesCase(t, tc)
		})
	}
}

// ============================================================
// CreateRequestWithGroup tests
// ============================================================

func setupDbmMetadataAPIForSwitchFlowTest(t *testing.T, serverURL string) {
	t.Helper()
	old := config.Cfg.Workflow.DbmApiMetadata
	config.Cfg.Workflow.DbmApiMetadata.Api = serverURL
	config.Cfg.Workflow.DbmApiMetadata.Token = "test-token"
	config.Cfg.Workflow.DbmApiMetadata.Timeout = time.Second
	t.Cleanup(func() {
		config.Cfg.Workflow.DbmApiMetadata = old
	})
}

func newSwitchExecutorForCreateRequestTests(t *testing.T) *SwitchExecutor {
	t.Helper()
	td := testutil.NewTestDbhaData(t)
	return &SwitchExecutor{
		hadata: td.DbhaData,
		dbmSync: &Synchronizer{
			cli: &dbm.Client{},
		},
	}
}

func TestCreateRequestWithGroup_QueryFailureWarnIncludesIPs(t *testing.T) {
	cases := []struct {
		name       string
		statusCode int
		ip         string
	}{
		{name: "http error", statusCode: http.StatusInternalServerError, ip: "127.0.0.5"},
		{name: "no response", statusCode: http.StatusOK, ip: "127.0.0.6"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			logs := installCaptureLogger(t)
			server := testutil.NewDbmMetadataTestServer(t, tc.statusCode, nil)
			setupDbmMetadataAPIForSwitchFlowTest(t, server.URL)

			executor := newSwitchExecutorForCreateRequestTests(t)
			group := &FailureGroup{
				BkCloudID: 1,
				DbType:    haprobe.DbTypeMySql,
				Instances: []FailureInstanceInfo{{IP: tc.ip, DbType: haprobe.DbTypeMySql}},
			}
			if got := executor.CreateRequestWithGroup(context.Background(), group); got != nil {
				t.Fatal("expected nil group metadata on query failure")
			}
			if logs.count("failed to query metadata from DBM", tc.ip) != 1 {
				t.Fatal("query failure warn must include the requested ips")
			}
			if group.OriginMetadataSet != nil {
				t.Fatal("origin metadata set must stay nil on query failure")
			}
		})
	}
}

func TestCreateRequestWithGroup_FilterUnavailableAndKeepAvailable(t *testing.T) {
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
		{BkCloudID: 1, IP: "127.0.0.4", Port: 3307, Status: dbm.Available},
	})
	setupDbmMetadataAPIForSwitchFlowTest(t, server.URL)

	executor := newSwitchExecutorForCreateRequestTests(t)
	group := &FailureGroup{
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{
			{IP: "127.0.0.3", DbType: haprobe.DbTypeMySql},
			{IP: "127.0.0.4", DbType: haprobe.DbTypeMySql},
		},
	}

	got := executor.CreateRequestWithGroup(context.Background(), group)
	if got == nil {
		t.Fatal("expected non-nil group metadata")
	}
	if _, ok := got.UnavailableKeys[instanceKey(1, "127.0.0.3", 3306)]; !ok {
		t.Fatal("unavailable key must be collected")
	}
	req := got.Request
	if !req.HasDbInstMetadata() {
		t.Fatal("expected request has metadata after filtering")
	}

	metas := req.GetDbInstMetadata()
	if len(metas) != 1 {
		t.Fatalf("expected 1 available metadata, got %d", len(metas))
	}
	if metas[0].IP != "127.0.0.4" {
		t.Fatalf("expected only available ip=127.0.0.4, got %s", metas[0].IP)
	}
}

// ============================================================
// classifyFailureInstancesByMetadata / special strategy tests
// ============================================================

func classifyTestInst(
	cloud int, ip string, port int, event haprobe.DbEventName,
) FailureInstanceInfo {
	return FailureInstanceInfo{
		BkCloudID: cloud,
		IP:        ip,
		Port:      port,
		BkBizID:   1,
		DbType:    haprobe.DbTypeMySql,
		EventName: event,
	}
}

func classifyTestMeta(cloud int, ip string, port int) *dbm.DbInstMetadata {
	return &dbm.DbInstMetadata{
		BkCloudID: cloud,
		IP:        ip,
		Port:      port,
		BkBizID:   1,
		Status:    dbm.Running,
	}
}

func groupMetadataForTest(req *switcher.Request, unavailable map[string]struct{}) *GroupMetadata {
	meta := &GroupMetadata{
		Request:           req,
		UnavailableKeys:   unavailable,
		AvailableKeys:     make(map[string]struct{}),
		AvailableHostKeys: make(map[string]struct{}),
	}
	for _, m := range req.InstData {
		meta.AvailableKeys[instanceKey(m.BkCloudID, m.IP, m.Port)] = struct{}{}
		meta.AvailableHostKeys[hostKey(m.BkCloudID, m.IP)] = struct{}{}
	}
	return meta
}

// TestClassifyFailureInstancesByMetadata verifies the classification of failure instances.
func TestClassifyFailureInstancesByMetadata(t *testing.T) {
	group := []FailureInstanceInfo{
		// 127.0.0.1 is available and present in req; 127.0.0.2 is unavailable and absent from req.
		classifyTestInst(0, "127.0.0.1", 3306, haprobe.DbEventNameDetectFailure),
		classifyTestInst(0, "127.0.0.2", 3306, haprobe.DbEventNameDetectFailure),
	}
	req := &switcher.Request{
		DbType:   haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{classifyTestMeta(0, "127.0.0.1", 3306)},
	}
	unavailable := map[string]struct{}{
		instanceKey(0, "127.0.0.2", 3306): {},
	}

	matchable, stale := classifyFailureInstancesByMetadata(group, groupMetadataForTest(req, unavailable))
	if len(matchable) != 1 {
		t.Fatalf("expected 1 matchable instance, got %d", len(matchable))
	}
	if matchable[0].IP != "127.0.0.1" {
		t.Fatalf("expected 127.0.0.1 to survive, got %s", matchable[0].IP)
	}
	if len(stale) != 0 {
		t.Fatalf("expected no stale instance, got %d", len(stale))
	}

	// Without any metadata every instance is stale.
	gotMatchable, gotStale := classifyFailureInstancesByMetadata(
		group, groupMetadataForTest(&switcher.Request{}, nil))
	if len(gotMatchable) != 0 {
		t.Fatalf("expected no matchable instance, got %d", len(gotMatchable))
	}
	if len(gotStale) != len(group) {
		t.Fatalf("expected %d stale instances, got %d", len(group), len(gotStale))
	}
}

// ============================================================
// Unavailable key collection / three-way classification tests
// ============================================================

func TestCreateRequestWithGroup_UnavailableKeys(t *testing.T) {
	cases := []struct {
		name       string
		metadatas  []*dbm.DbInstMetadata
		wantKeys   []string
		wantUsable int
	}{
		{
			name: "all unavailable",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
			},
			wantKeys: []string{instanceKey(1, "127.0.0.3", 3306)},
		},
		{
			name: "unavailable then available on same key",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Available},
			},
			wantKeys:   []string{instanceKey(1, "127.0.0.3", 3306)},
			wantUsable: 1,
		},
		{
			name: "available then unavailable on same key",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Available},
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
			},
			wantKeys:   []string{instanceKey(1, "127.0.0.3", 3306)},
			wantUsable: 1,
		},
		{
			name: "different unavailable keys",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
				{BkCloudID: 1, IP: "127.0.0.4", Port: 3307, Status: dbm.Unavailable},
			},
			wantKeys: []string{
				instanceKey(1, "127.0.0.3", 3306), instanceKey(1, "127.0.0.4", 3307),
			},
		},
		{
			name: "running and available are usable",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Running},
				{BkCloudID: 1, IP: "127.0.0.4", Port: 3307, Status: dbm.Available},
			},
			wantUsable: 2,
		},
		{
			name: "different cloud does not overwrite",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Unavailable},
				{BkCloudID: 2, IP: "127.0.0.3", Port: 3306, Status: dbm.Available},
			},
			wantKeys:   []string{instanceKey(1, "127.0.0.3", 3306)},
			wantUsable: 1,
		},
		{
			name: "multiple usable records on same key",
			metadatas: []*dbm.DbInstMetadata{
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Running},
				{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Available},
			},
			wantUsable: 2,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, tc.metadatas)
			setupDbmMetadataAPIForSwitchFlowTest(t, server.URL)
			executor := newSwitchExecutorForCreateRequestTests(t)
			group := &FailureGroup{
				BkCloudID: 1,
				DbType:    haprobe.DbTypeMySql,
				Instances: []FailureInstanceInfo{{IP: "127.0.0.3", DbType: haprobe.DbTypeMySql}},
			}

			got := executor.CreateRequestWithGroup(context.Background(), group)
			if got == nil {
				t.Fatal("expected non-nil group metadata")
			}
			if len(got.UnavailableKeys) != len(tc.wantKeys) {
				t.Fatalf("unavailable keys = %v, want %v", got.UnavailableKeys, tc.wantKeys)
			}
			for _, key := range tc.wantKeys {
				if _, ok := got.UnavailableKeys[key]; !ok {
					t.Fatalf("unavailable key %s not collected", key)
				}
			}
			if len(got.Request.InstData) != tc.wantUsable {
				t.Fatalf("usable metadata = %d, want %d", len(got.Request.InstData), tc.wantUsable)
			}
			if tc.wantUsable > 0 && len(got.AvailableKeys) == 0 {
				t.Fatal("available keys must not be empty when usable metadata exists")
			}
			for _, meta := range got.Request.InstData {
				if meta.Status == dbm.Unavailable {
					t.Fatal("unavailable record leaked into InstData")
				}
				key := instanceKey(meta.BkCloudID, meta.IP, meta.Port)
				if _, ok := got.AvailableKeys[key]; !ok {
					t.Fatalf("available key %s not collected", key)
				}
				if _, ok := got.AvailableHostKeys[hostKey(meta.BkCloudID, meta.IP)]; !ok {
					t.Fatalf("available host key for %s not collected", key)
				}
			}
			if len(group.OriginMetadataSet) != len(tc.metadatas) {
				t.Fatalf("origin metadata set = %d, want %d", len(group.OriginMetadataSet), len(tc.metadatas))
			}
		})
	}
}

func TestCreateRequestWithGroup_OriginMetadataSetOnFailure(t *testing.T) {
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, nil)
	setupDbmMetadataAPIForSwitchFlowTest(t, server.URL)
	executor := newSwitchExecutorForCreateRequestTests(t)

	group := &FailureGroup{
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{{IP: "127.0.0.1", DbType: haprobe.DbTypeMySql}},
	}
	if got := executor.CreateRequestWithGroup(context.Background(), group); got != nil {
		t.Fatal("expected nil group metadata when dbm returns no response")
	}
	if group.OriginMetadataSet != nil {
		t.Fatal("origin metadata set must stay nil on query failure")
	}

	empty := &FailureGroup{BkCloudID: 1, DbType: haprobe.DbTypeMySql}
	if got := executor.CreateRequestWithGroup(context.Background(), empty); got != nil {
		t.Fatal("expected nil group metadata for empty ips")
	}
	if empty.OriginMetadataSet != nil {
		t.Fatal("origin metadata set must stay nil for empty ips")
	}
}

func TestClassifyFailureInstancesByMetadata_Classification(t *testing.T) {
	inst := func(cloud int, ip string, port int) FailureInstanceInfo {
		return FailureInstanceInfo{
			BkCloudID: cloud, IP: ip, Port: port, BkBizID: 100,
			DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
		}
	}
	meta := func(cloud int, ip string, port int) *dbm.DbInstMetadata {
		return &dbm.DbInstMetadata{
			BkCloudID: cloud, IP: ip, Port: port, Status: dbm.Running,
		}
	}
	cases := []struct {
		name          string
		group         []FailureInstanceInfo
		req           *switcher.Request
		unavailable   map[string]struct{}
		wantMatchable []string
		wantStale     []string
	}{
		{
			name:  "available wins over unavailable on same key",
			group: []FailureInstanceInfo{inst(1, "127.0.0.1", 3306)},
			req:   &switcher.Request{InstData: []*dbm.DbInstMetadata{meta(1, "127.0.0.1", 3306)}},
			unavailable: map[string]struct{}{
				instanceKey(1, "127.0.0.1", 3306): {},
			},
			wantMatchable: []string{"127.0.0.1"},
		},
		{
			name:  "unavailable key is excluded",
			group: []FailureInstanceInfo{inst(1, "127.0.0.2", 3306)},
			req:   &switcher.Request{},
			unavailable: map[string]struct{}{
				instanceKey(1, "127.0.0.2", 3306): {},
			},
		},
		{
			name:      "unmatched key on host without metadata is stale",
			group:     []FailureInstanceInfo{inst(1, "127.0.0.3", 3306)},
			req:       &switcher.Request{},
			wantStale: []string{"127.0.0.3"},
		},
		{
			name:  "unmatched key on host with only unavailable metadata is stale",
			group: []FailureInstanceInfo{inst(1, "127.0.0.4", 3306)},
			req:   &switcher.Request{},
			unavailable: map[string]struct{}{
				instanceKey(1, "127.0.0.4", 3307): {},
			},
			wantStale: []string{"127.0.0.4"},
		},
		{
			name:      "unmatched key on host with available metadata is stale",
			group:     []FailureInstanceInfo{inst(1, "127.0.0.5", 3306)},
			req:       &switcher.Request{InstData: []*dbm.DbInstMetadata{meta(1, "127.0.0.5", 3307)}},
			wantStale: []string{"127.0.0.5"},
		},
		{
			name: "mixed three-way classification",
			group: []FailureInstanceInfo{
				inst(1, "127.0.0.1", 3306), inst(1, "127.0.0.2", 3306), inst(1, "127.0.0.3", 3306),
			},
			req: &switcher.Request{InstData: []*dbm.DbInstMetadata{meta(1, "127.0.0.1", 3306)}},
			unavailable: map[string]struct{}{
				instanceKey(1, "127.0.0.2", 3306): {},
			},
			wantMatchable: []string{"127.0.0.1"},
			wantStale:     []string{"127.0.0.3"},
		},
		{
			name:  "cloud id mismatch is not excluded",
			group: []FailureInstanceInfo{inst(2, "127.0.0.1", 3306)},
			req:   &switcher.Request{},
			unavailable: map[string]struct{}{
				instanceKey(1, "127.0.0.1", 3306): {},
			},
			wantStale: []string{"127.0.0.1"},
		},
		{
			name: "stale instance excludes its whole host",
			group: []FailureInstanceInfo{
				inst(1, "127.0.0.1", 3306),
				inst(1, "127.0.0.1", 3307),
				inst(1, "127.0.0.2", 3307),
			},
			req: &switcher.Request{InstData: []*dbm.DbInstMetadata{
				meta(1, "127.0.0.1", 3307), meta(1, "127.0.0.2", 3307),
			}},
			wantMatchable: []string{"127.0.0.2"},
			wantStale:     []string{"127.0.0.1"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			original := append([]FailureInstanceInfo(nil), tc.group...)
			gotMatchable, gotStale := classifyFailureInstancesByMetadata(
				tc.group, groupMetadataForTest(tc.req, tc.unavailable))
			assertInstanceIPs(t, gotMatchable, tc.wantMatchable)
			assertInstanceIPs(t, gotStale, tc.wantStale)
			if len(original) != len(tc.group) {
				t.Fatal("input slice length changed")
			}
			for i := range original {
				if original[i].Port != tc.group[i].Port || original[i].IP != tc.group[i].IP {
					t.Fatal("input slice was modified")
				}
			}
		})
	}
}

func TestClassifyFailureInstancesByMetadata_WarnsWithInstanceKeys(t *testing.T) {
	logs := installCaptureLogger(t)
	inst := func(ip string, port int) FailureInstanceInfo {
		return FailureInstanceInfo{
			BkCloudID: 1, IP: ip, Port: port, BkBizID: 100,
			DbType: haprobe.DbTypeMySql, EventName: haprobe.DbEventNameDetectFailure,
		}
	}
	req := &switcher.Request{InstData: []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.3", Port: 3307, Status: dbm.Available},
	}}
	unavailable := map[string]struct{}{instanceKey(1, "127.0.0.1", 3306): {}}
	group := []FailureInstanceInfo{
		inst("127.0.0.1", 3306),
		inst("127.0.0.2", 3306),
		inst("127.0.0.3", 3306),
		inst("127.0.0.3", 3307),
	}
	classifyFailureInstancesByMetadata(group, groupMetadataForTest(req, unavailable))

	cases := []struct {
		reason string
		key    string
	}{
		{"reason: metadata unavailable", instanceKey(1, "127.0.0.1", 3306)},
		{"treat failure instance as stale", instanceKey(1, "127.0.0.2", 3306)},
		{"treat failure instance as stale", instanceKey(1, "127.0.0.3", 3306)},
		{"reason: host has stale metadata", instanceKey(1, "127.0.0.3", 3307)},
	}
	for _, tc := range cases {
		if logs.count(tc.reason, tc.key) != 1 {
			t.Fatalf("expected one warn containing %q and %q", tc.reason, tc.key)
		}
	}
}

func assertInstanceIPs(t *testing.T, got []FailureInstanceInfo, want []string) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("got %d instances %v, want %v", len(got), got, want)
	}
	for i := range got {
		if got[i].IP != want[i] {
			t.Fatalf("instance %d = %s, want %s", i, got[i].IP, want[i])
		}
	}
}

// ============================================================
// SyncStaleInstances tests
// ============================================================

func TestSyncStaleInstances_DeleteAndWriteBack(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	old := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}
	if err := td.GormDB.Create(old).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}

	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available},
		},
	}
	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	if err := s.SyncStaleInstances(context.Background(), stale, req.InstData, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.9", 3307).Count(&writtenCnt)
	if staleCnt != 0 || writtenCnt != 1 {
		t.Fatalf("stale rows = %d, written rows = %d, want 0 and 1", staleCnt, writtenCnt)
	}
}

// TestSyncStaleInstances_WriteFailureKeepsRemovedRows verifies that a failing write-back does not
// bring back the cache rows removed before it.
func TestSyncStaleInstances_WriteFailureKeepsRemovedRows(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	old := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}
	if err := td.GormDB.Create(old).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	// Abort inserts so the write-back fails after the stale row has been removed.
	testutil.CreateFailInsertTrigger(t, td.GormDB)

	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available},
		},
	}
	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	if err := s.SyncStaleInstances(context.Background(), stale, req.InstData, time.Now()); err == nil {
		t.Fatal("expected sync error when write fails")
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.9", 3307).Count(&writtenCnt)
	if staleCnt != 0 || writtenCnt != 0 {
		t.Fatalf("stale rows = %d, written rows = %d, want 0 and 0: "+
			"the removal is kept and nothing is written back", staleCnt, writtenCnt)
	}
}

// TestSyncStaleInstances_HandlesManyRowsInBatches verifies that stale rows are removed and host
// metadata written back across several batches.
func TestSyncStaleInstances_HandlesManyRowsInBatches(t *testing.T) {
	// The test database limits the number of parameters of one statement, so a smaller batch is used.
	oldBatchSize := staleSyncBatchSize
	staleSyncBatchSize = 40
	t.Cleanup(func() { staleSyncBatchSize = oldBatchSize })

	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}

	const total = 130
	stale := make([]FailureInstanceInfo, 0, total)
	metadatas := make([]*dbm.DbInstMetadata, 0, total)
	for i := 0; i < total; i++ {
		stale = append(stale, FailureInstanceInfo{BkCloudID: 1, IP: "127.0.0.8", Port: 20000 + i})
		metadatas = append(metadatas, &dbm.DbInstMetadata{
			BkCloudID: 1, IP: "127.0.0.9", Port: 30000 + i, Status: dbm.Available,
		})
	}
	rows := make([]*hamodel.DbmMetadata, 0, total)
	for i := 0; i < total; i++ {
		rows = append(rows, &hamodel.DbmMetadata{
			BkCloudID: 1, IP: "127.0.0.8", Port: 20000 + i, Status: string(dbm.Running),
		})
	}
	if err := td.GormDB.CreateInBatches(rows, 20).Error; err != nil {
		t.Fatalf("failed to insert stale rows: %v", err)
	}

	if err := s.SyncStaleInstances(context.Background(), stale, metadatas, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ?", "127.0.0.8").Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ?", "127.0.0.9").Count(&writtenCnt)
	if staleCnt != 0 || writtenCnt != total {
		t.Fatalf("stale rows = %d, written rows = %d, want 0 and %d", staleCnt, writtenCnt, total)
	}
}

// TestSyncStaleInstances_CancelledContext verifies that nothing is removed or written back when the
// context is already done.
func TestSyncStaleInstances_CancelledContext(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	if err := td.GormDB.Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	metadatas := []*dbm.DbInstMetadata{{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available}}
	if err := s.SyncStaleInstances(ctx, stale, metadatas, time.Now()); err == nil {
		t.Fatal("expected an error when the context is done")
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.9", 3307).Count(&writtenCnt)
	if staleCnt != 1 || writtenCnt != 0 {
		t.Fatalf("stale rows = %d, written rows = %d, want 1 and 0", staleCnt, writtenCnt)
	}
}

// TestSyncStaleInstances_FailedRemovalStopsBeforeWriteBack verifies that a failing removal leaves
// the cache rows in place and that no host metadata is written back.
func TestSyncStaleInstances_FailedRemovalStopsBeforeWriteBack(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	if err := td.GormDB.Create(&hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	testutil.CreateFailDeleteTrigger(t, td.GormDB)

	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	metadatas := []*dbm.DbInstMetadata{{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available}}
	if err := s.SyncStaleInstances(context.Background(), stale, metadatas, time.Now()); err == nil {
		t.Fatal("expected an error when the removal fails")
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.9", 3307).Count(&writtenCnt)
	if staleCnt != 1 || writtenCnt != 0 {
		t.Fatalf("stale rows = %d, written rows = %d, want 1 and 0", staleCnt, writtenCnt)
	}
}

// TestMetadataKeyCondition verifies the condition built for the given instances.
func TestMetadataKeyCondition(t *testing.T) {
	cases := []struct {
		name     string
		insts    []FailureInstanceInfo
		wantCond string
		wantArgs []interface{}
	}{
		{
			name:     "one instance",
			insts:    []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.1", Port: 3306}},
			wantCond: "((bk_cloud_id = ? AND ip = ? AND port = ?))",
			wantArgs: []interface{}{1, "127.0.0.1", 3306},
		},
		{
			name: "several instances",
			insts: []FailureInstanceInfo{
				{BkCloudID: 1, IP: "127.0.0.1", Port: 3306},
				{BkCloudID: 2, IP: "127.0.0.2", Port: 3307},
			},
			wantCond: "((bk_cloud_id = ? AND ip = ? AND port = ?) OR (bk_cloud_id = ? AND ip = ? AND port = ?))",
			wantArgs: []interface{}{1, "127.0.0.1", 3306, 2, "127.0.0.2", 3307},
		},
		{
			// Values are passed as parameters, so they never become part of the statement.
			name:     "value with quotes is kept as a parameter",
			insts:    []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.1' OR '1", Port: 3306}},
			wantCond: "((bk_cloud_id = ? AND ip = ? AND port = ?))",
			wantArgs: []interface{}{1, "127.0.0.1' OR '1", 3306},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			cond, args := metadataKeyCondition(tc.insts)
			if cond != tc.wantCond {
				t.Fatalf("cond = %q, want %q", cond, tc.wantCond)
			}
			if !reflect.DeepEqual(args, tc.wantArgs) {
				t.Fatalf("args = %v, want %v", args, tc.wantArgs)
			}
		})
	}
}

// TestMetadataKeyCondition_MatchesOnlyGivenKeys verifies that the condition matches the rows of the
// given instances only: an IP or a port that belongs to another instance does not make a row match.
func TestMetadataKeyCondition_MatchesOnlyGivenKeys(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	for _, row := range []*hamodel.DbmMetadata{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running)},
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3307, Status: string(dbm.Running)},
		{BkCloudID: 2, IP: "127.0.0.1", Port: 3306, Status: string(dbm.Running)},
	} {
		if err := td.GormDB.Create(row).Error; err != nil {
			t.Fatalf("failed to insert row: %v", err)
		}
	}

	cond, args := metadataKeyCondition([]FailureInstanceInfo{
		{BkCloudID: 1, IP: "127.0.0.1", Port: 3307},
		{BkCloudID: 2, IP: "127.0.0.1", Port: 3306},
	})
	var rows []hamodel.DbmMetadata
	if err := td.GormDB.Where(cond, args...).Order("bk_cloud_id, port").Find(&rows).Error; err != nil {
		t.Fatalf("failed to query with the key condition: %v", err)
	}
	if len(rows) != 2 || rows[0].BkCloudID != 1 || rows[0].Port != 3307 ||
		rows[1].BkCloudID != 2 || rows[1].Port != 3306 {
		got := make([]string, 0, len(rows))
		for _, row := range rows {
			got = append(got, fmt.Sprintf("%d/%s:%d", row.BkCloudID, row.IP, row.Port))
		}
		t.Fatalf("matched rows = %v, want [1/127.0.0.1:3307 2/127.0.0.1:3306]", got)
	}
}

// TestRemoveStaleRows_SkipsEmptyBatch verifies that nothing is executed for an empty batch.
func TestRemoveStaleRows_SkipsEmptyBatch(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	row := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}
	if err := td.GormDB.Create(row).Error; err != nil {
		t.Fatalf("failed to insert row: %v", err)
	}

	// A statement would remove the row, because the row is older than queriedAt.
	removed, err := s.removeStaleRows(context.Background(), nil, time.Now().Add(time.Hour))
	if err != nil || removed != 0 {
		t.Fatalf("removed = %d, err = %v, want 0 and no error", removed, err)
	}
	var rows int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).Where("ip = ?", "127.0.0.8").Count(&rows)
	if rows != 1 {
		t.Fatalf("rows = %d, want 1: the row must be left untouched", rows)
	}
}

func TestSyncStaleInstances_DeleteUsesInstanceCloudID(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	for _, cloud := range []int{1, 2} {
		row := &hamodel.DbmMetadata{
			BkCloudID: cloud, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
		}
		if err := td.GormDB.Create(row).Error; err != nil {
			t.Fatalf("failed to insert row for cloud %d: %v", cloud, err)
		}
	}
	metadatas := []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available},
	}
	stale := []FailureInstanceInfo{{BkCloudID: 2, IP: "127.0.0.8", Port: 3306}}
	if err := s.SyncStaleInstances(context.Background(), stale, metadatas, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var cloudOne, cloudTwo int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("bk_cloud_id = ? AND ip = ? AND port = ?", 1, "127.0.0.8", 3306).Count(&cloudOne)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("bk_cloud_id = ? AND ip = ? AND port = ?", 2, "127.0.0.8", 3306).Count(&cloudTwo)
	if cloudOne != 1 || cloudTwo != 0 {
		t.Fatalf("cloud 1 rows = %d, cloud 2 rows = %d, want 1 and 0", cloudOne, cloudTwo)
	}
}

func TestSyncStaleInstances_PreservesJSONColumns(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	metadatas := []*dbm.DbInstMetadata{
		{
			BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available,
			Receiver: []dbm.DbmMetadataSlaveInfo{{Ip: "127.0.0.10", Port: 3308, Status: dbm.Running}},
		},
	}
	if err := s.SyncStaleInstances(context.Background(), nil, metadatas, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var row hamodel.DbmMetadata
	if err := td.GormDB.Where("bk_cloud_id = ? AND ip = ? AND port = ?",
		1, "127.0.0.9", 3307).First(&row).Error; err != nil {
		t.Fatalf("failed to read written row: %v", err)
	}
	if !strings.Contains(row.Receiver, "127.0.0.10") {
		t.Fatalf("receiver column = %q, want serialized receiver", row.Receiver)
	}
	if row.BindEntry == "" {
		t.Fatal("bind entry column must be serialized")
	}
}

// TestSyncStaleInstances_KeepsRowsRefreshedAfterQuery verifies that a row refreshed by the metadata
// sync after the DBM query is kept, because DBM has started to return the instance again.
func TestSyncStaleInstances_KeepsRowsRefreshedAfterQuery(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	old := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}
	if err := td.GormDB.Create(old).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	refreshedAt := time.Now().Add(time.Hour)
	if err := td.GormDB.Model(old).UpdateColumn(hamodel.DbmMetadataFieldUpdatedAt, refreshedAt).Error; err != nil {
		t.Fatalf("failed to refresh stale row: %v", err)
	}

	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available},
		},
	}
	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	if err := s.SyncStaleInstances(context.Background(), stale, req.InstData, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var staleCnt, writtenCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.9", 3307).Count(&writtenCnt)
	if staleCnt != 1 || writtenCnt != 1 {
		t.Fatalf("stale rows = %d, written rows = %d, want 1 and 1", staleCnt, writtenCnt)
	}
}

// TestSyncStaleInstances_DeletesRowsWithoutUpdatedAt verifies that a row whose refresh once failed,
// leaving updated_at NULL, is still removed.
func TestSyncStaleInstances_DeletesRowsWithoutUpdatedAt(t *testing.T) {
	td := testutil.NewTestDbhaData(t)
	s := &Synchronizer{db: td.DbhaData.DB}
	old := &hamodel.DbmMetadata{
		BkCloudID: 1, IP: "127.0.0.8", Port: 3306, Status: string(dbm.Running),
	}
	if err := td.GormDB.Create(old).Error; err != nil {
		t.Fatalf("failed to insert stale row: %v", err)
	}
	if err := td.GormDB.Model(old).UpdateColumn(hamodel.DbmMetadataFieldUpdatedAt, nil).Error; err != nil {
		t.Fatalf("failed to clear updated_at: %v", err)
	}

	req := &switcher.Request{
		DbType: haprobe.DbTypeMySql,
		InstData: []*dbm.DbInstMetadata{
			{BkCloudID: 1, IP: "127.0.0.9", Port: 3307, Status: dbm.Available},
		},
	}
	stale := []FailureInstanceInfo{{BkCloudID: 1, IP: "127.0.0.8", Port: 3306}}
	if err := s.SyncStaleInstances(context.Background(), stale, req.InstData, time.Now()); err != nil {
		t.Fatalf("SyncStaleInstances failed: %v", err)
	}

	var staleCnt int64
	td.GormDB.Model(&hamodel.DbmMetadata{}).
		Where("ip = ? AND port = ?", "127.0.0.8", 3306).Count(&staleCnt)
	if staleCnt != 0 {
		t.Fatalf("stale rows = %d, want 0", staleCnt)
	}
}

// ============================================================
// Query time tests
// ============================================================

// TestCreateRequestWithGroup_RecordsQueryTime verifies that the query time is the time the DBM
// metadata query was issued.
func TestCreateRequestWithGroup_RecordsQueryTime(t *testing.T) {
	server := testutil.NewDbmMetadataTestServer(t, http.StatusOK, []*dbm.DbInstMetadata{
		{BkCloudID: 1, IP: "127.0.0.3", Port: 3306, Status: dbm.Available},
	})
	setupDbmMetadataAPIForSwitchFlowTest(t, server.URL)
	executor := newSwitchExecutorForCreateRequestTests(t)
	group := &FailureGroup{
		BkCloudID: 1,
		DbType:    haprobe.DbTypeMySql,
		Instances: []FailureInstanceInfo{{IP: "127.0.0.3", DbType: haprobe.DbTypeMySql}},
	}

	before := time.Now()
	got := executor.CreateRequestWithGroup(context.Background(), group)
	after := time.Now()
	if got == nil {
		t.Fatal("expected group metadata")
	}
	if got.QueriedAt.Before(before) || got.QueriedAt.After(after) {
		t.Fatalf("QueriedAt = %v, want a time within [%v, %v]", got.QueriedAt, before, after)
	}
}
