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

package provider

import (
	"k8s-dbs/metadata/model"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestVMStorageReplicas(t *testing.T) {
	require.Equal(t, 2, vmStorageReplicas(`{"componentList":[
        {"componentName":"vmselect","replicas":4},{"componentName":"vmstorage","replicas":2}]}`))
	for _, invalid := range []string{
		"", "{}", `{"componentList":[{"componentName":"vmstorage","replicas":-1}]}`,
		`{"componentList":[{"componentName":"vmstorage","replicas":1},{"componentName":"vmstorage","replicas":2}]}`,
	} {
		require.Zero(t, vmStorageReplicas(invalid))
	}
}

func TestVMStorageEntryEnabled(t *testing.T) {
	const annotations = `{"service.kubernetes.io/tke-existed-lbid":"lb-test"}`
	services := []model.K8sClusterServiceModel{
		{ServiceName: "vm-vminsert-vminsert-clb", ExternalAddrs: "vm.example.com:8480", Annotations: annotations},
		{ServiceName: "vm-vmselect-vmselect-clb", ExternalAddrs: "vm.example.com:8481", Annotations: annotations},
		{ServiceName: "vm-vmstorage-clb-storage-0", ExternalAddrs: "vm.example.com:8000", Annotations: annotations},
		{ServiceName: "vm-vmstorage-clb-storage-1", ExternalAddrs: "vm.example.com:8001", Annotations: annotations},
	}
	cluster := model.VMStorageCluster{ClusterName: "vm", Services: services}
	require.True(t, vmStorageEntryEnabled(cluster, 2))
	require.False(t, vmStorageEntryEnabled(cluster, 0))
	require.False(t, vmStorageEntryEnabled(cluster, 3))
	cluster.Services = services[:2]
	require.False(t, vmStorageEntryEnabled(cluster, 2), "源 CLB 不能替代实例 Service")
	for _, tt := range []struct {
		name   string
		change func(s *model.K8sClusterServiceModel)
	}{
		{"pending VIP", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "" }},
		{"wrong VIP", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "other.example.com:8001" }},
		{"wrong port", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "vm.example.com:8000" }},
		{"wrong instance", func(s *model.K8sClusterServiceModel) { s.ServiceName = "vm-vmstorage-clb-storage-2" }},
		{"wrong CLB", func(s *model.K8sClusterServiceModel) {
			s.Annotations = `{"service.kubernetes.io/loadbalance-id":"other"}`
		}},
		{"conflicting CLBs", func(s *model.K8sClusterServiceModel) {
			s.Annotations = `{"service.kubernetes.io/tke-existed-lbid":"lb-test","service.kubernetes.io/loadbalance-id":"other"}`
		}},
	} {
		t.Run(tt.name, func(t *testing.T) {
			cluster.Services = append([]model.K8sClusterServiceModel(nil), services...)
			tt.change(&cluster.Services[3])
			require.False(t, vmStorageEntryEnabled(cluster, 2))
		})
	}
}
