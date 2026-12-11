/*
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.

Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.

Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at
https://opensource.org/licenses/MIT

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package informers

import (
	"bytes"
	"encoding/json"
	"fmt"
	"log/slog"
	"testing"

	coreconst "k8s-dbs/core/constant"
	metaentity "k8s-dbs/metadata/entity"
	metaprovider "k8s-dbs/metadata/provider"

	"github.com/pkg/errors"
	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/client-go/tools/cache"
)

const privateCallbackData = "private-payload-not-for-logs"

func captureCallbackLogs(t *testing.T, run func()) []map[string]any {
	t.Helper()
	var buf bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&buf, &slog.HandlerOptions{Level: slog.LevelDebug})))
	defer slog.SetDefault(previous)
	run()
	require.NotContains(t, buf.String(), privateCallbackData)
	var records []map[string]any
	for dec := json.NewDecoder(&buf); dec.More(); {
		var record map[string]any
		require.NoError(t, dec.Decode(&record))
		records = append(records, record)
	}
	return records
}

func callbackObject() *unstructured.Unstructured {
	return &unstructured.Unstructured{Object: map[string]any{
		"metadata": map[string]any{
			"name": "resource", "namespace": "ns",
			"labels":      map[string]any{coreconst.InstanceName: "cluster"},
			"annotations": map[string]any{"secret": privateCallbackData},
		},
		"spec":   map[string]any{"clusterName": "cluster"},
		"status": map[string]any{"phase": "Creating"},
	}}
}

func TestCallbackConversionErrors(t *testing.T) {
	for _, tc := range []struct {
		kind   string
		update func(any, any)
	}{
		{"Cluster", new(ClusterInformer).OnUpdate},
		{"Component", new(ComponentInformer).OnUpdate},
		{"OpsRequest", new(OpsRequestInformer).OnUpdate},
	} {
		t.Run(tc.kind, func(t *testing.T) {
			obj := callbackObject()
			obj.Object["status"] = false // not convertible to the typed status struct
			records := captureCallbackLogs(t, func() { tc.update(nil, obj) })
			require.Len(t, records, 1)
			require.Contains(t, records[0]["msg"], "newObj to "+tc.kind)
			require.Equal(t, "ns", records[0]["namespace"])
			require.NotEmpty(t, records[0]["error"])
			require.NotContains(t, records[0], "error_source")

			records = captureCallbackLogs(t, func() { tc.update(nil, map[string]string{"token": privateCallbackData}) })
			require.Len(t, records, 1)
			require.Equal(t, "map[string]string", records[0]["objectType"])
		})
	}
}

type callbackClusters struct {
	metaprovider.K8sCrdClusterProvider
	entity *metaentity.K8sCrdClusterEntity
	err    error
}

func (c callbackClusters) FindByParams(*metaentity.ClusterQueryParams) (*metaentity.K8sCrdClusterEntity, error) {
	return c.entity, c.err
}

func callbackDBError() error { return errors.New("db unavailable") }

func requireCallbackSource(t *testing.T, record map[string]any) {
	t.Helper()
	require.Contains(t, record["error"], "db unavailable")
	source, ok := record["error_source"].(map[string]any)
	require.True(t, ok, "missing error_source in %v", record)
	require.Contains(t, source["function"], "callbackDBError")
}

func TestCallbackClusterLookup(t *testing.T) {
	cfg := &metaentity.K8sClusterConfigEntity{ID: 17, Token: privateCallbackData}
	obj := callbackObject()
	svc := &corev1.Service{ObjectMeta: metav1.ObjectMeta{
		Name: "resource", Namespace: "ns", Labels: map[string]string{coreconst.InstanceName: "cluster"},
	}}
	for _, tc := range []struct {
		name, field string
		run         func(callbackClusters)
	}{
		{"cluster", "clusterName", func(c callbackClusters) { NewClusterInformer(cfg, c).OnUpdate(nil, obj) }},
		{"component", "componentName", func(c callbackClusters) { NewComponentInformer(cfg, c, nil).OnUpdate(nil, obj) }},
		{"opsRequest", "opsRequestName", func(c callbackClusters) { NewOpsRequestInformer(cfg, c, nil).OnUpdate(nil, obj) }},
		{"service", "service", func(c callbackClusters) { NewServiceInformer(cfg, c, nil).onAddOrUpdate(svc) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			records := captureCallbackLogs(t, func() { tc.run(callbackClusters{}) })
			require.Len(t, records, 1)
			require.Equal(t, "DEBUG", records[0]["level"])
			require.NotContains(t, records[0], "error")
			require.NotContains(t, records[0], "error_source")

			records = captureCallbackLogs(t, func() {
				tc.run(callbackClusters{
					entity: &metaentity.K8sCrdClusterEntity{Description: privateCallbackData},
					err:    fmt.Errorf("lookup: %w", callbackDBError()),
				})
			})
			require.Len(t, records, 1)
			require.Equal(t, "ERROR", records[0]["level"])
			require.Equal(t, float64(17), records[0]["k8sClusterConfigID"])
			require.Equal(t, "ns", records[0]["namespace"])
			require.Equal(t, "resource", records[0][tc.field])
			requireCallbackSource(t, records[0])
		})
	}
}

type callbackOps struct {
	metaprovider.K8sCrdOpsRequestProvider
	matches []*metaentity.K8sCrdOpsRequestEntity
}

func (o callbackOps) FindOpsRequestByParams(*metaentity.OpsRequestQueryParams) (
	[]*metaentity.K8sCrdOpsRequestEntity, error,
) {
	return o.matches, nil
}

func TestCallbackOpsRequestMatchCount(t *testing.T) {
	cluster := callbackClusters{entity: &metaentity.K8sCrdClusterEntity{ID: 23}}
	for _, tc := range []struct {
		count int
		level string
	}{{0, "DEBUG"}, {2, "WARN"}} {
		t.Run(tc.level, func(t *testing.T) {
			ops := callbackOps{matches: make([]*metaentity.K8sCrdOpsRequestEntity, tc.count)}
			o := NewOpsRequestInformer(&metaentity.K8sClusterConfigEntity{}, cluster, ops)
			records := captureCallbackLogs(t, func() { o.OnUpdate(nil, callbackObject()) })
			require.Len(t, records, 1)
			require.Equal(t, tc.level, records[0]["level"])
			require.Equal(t, "resource", records[0]["opsRequestName"])
			require.NotContains(t, records[0], "error")
			if tc.count > 1 {
				require.Equal(t, float64(tc.count), records[0]["count"])
			}
		})
	}
}

type callbackComponents struct {
	metaprovider.K8sCrdComponentProvider
}

func (callbackComponents) FindComponentsByParams(*metaentity.ComponentQueryParams) (
	[]*metaentity.K8sCrdComponentEntity, error,
) {
	return []*metaentity.K8sCrdComponentEntity{{Status: "before"}}, nil
}

func (callbackComponents) UpdateComponent(*metaentity.K8sCrdComponentEntity) (uint64, error) {
	return 0, fmt.Errorf("failed to update component with entity: %s: %w", privateCallbackData, callbackDBError())
}

func TestCallbackComponentUpdateFailure(t *testing.T) {
	c := callbackClusters{entity: &metaentity.K8sCrdClusterEntity{ID: 23, Status: "cluster-phase"}}
	o := NewComponentInformer(&metaentity.K8sClusterConfigEntity{}, c, callbackComponents{})
	records := captureCallbackLogs(t, func() { o.OnUpdate(nil, callbackObject()) })
	require.Len(t, records, 2)
	require.Equal(t, "before", records[0]["oldPhase"])
	require.Equal(t, "Creating", records[0]["newPhase"])
	require.Equal(t, float64(23), records[1]["crdClusterId"])
	requireCallbackSource(t, records[1])
}

type callbackServices struct {
	metaprovider.K8sClusterServiceProvider
	deleteErr error
}

func (callbackServices) UpsertSingleService(*metaentity.K8sClusterServiceEntity) error {
	return callbackDBError()
}

func (s callbackServices) DeleteByClusterIDAndServiceName(uint64, string) (uint64, error) {
	return 1, s.deleteErr
}

func (callbackServices) CountExternalByClusterID(uint64) (int64, error) { return 0, callbackDBError() }

func TestCallbackServiceProviderFailures(t *testing.T) {
	c := callbackClusters{entity: &metaentity.K8sCrdClusterEntity{ID: 23}}
	svc := &corev1.Service{ObjectMeta: metav1.ObjectMeta{
		Name: "svc", Namespace: "ns", Labels: map[string]string{coreconst.InstanceName: "cluster"},
		Annotations: map[string]string{"secret": privateCallbackData},
	}}
	for _, tc := range []struct {
		name, level string
		deleteErr   error
		run         func(*ServiceInformer)
	}{
		{"upsert", "ERROR", nil, func(s *ServiceInformer) { s.onAddOrUpdate(svc) }},
		{"delete", "WARN", callbackDBError(), func(s *ServiceInformer) { s.onDelete(svc) }},
		{"count", "ERROR", nil, func(s *ServiceInformer) { s.onDelete(cache.DeletedFinalStateUnknown{Obj: svc}) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			o := NewServiceInformer(&metaentity.K8sClusterConfigEntity{}, c, callbackServices{deleteErr: tc.deleteErr})
			records := captureCallbackLogs(t, func() { tc.run(o) })
			require.Len(t, records, 1)
			require.Equal(t, tc.level, records[0]["level"])
			require.Equal(t, "svc", records[0]["service"])
			require.Equal(t, "ns", records[0]["namespace"])
			requireCallbackSource(t, records[0])
		})
	}
}
