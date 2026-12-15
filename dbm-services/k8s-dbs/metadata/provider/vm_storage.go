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
	"encoding/json"
	coreconst "k8s-dbs/core/constant"
	coreutil "k8s-dbs/core/util"
	"k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/model"
	"strconv"
	"strings"
)

// FindVMStorageSummaries 从发布规格和 Service informer 同步的元数据批量获取存储入口状态。
func (k *K8sCrdClusterProviderImpl) FindVMStorageSummaries(
	clusterIDs, crdClusterIDs []uint64,
) ([]entity.VMStorageSummary, error) {
	clusters, err := k.clusterDbAccess.FindVMStorageClusters(clusterIDs, crdClusterIDs)
	if err != nil {
		return nil, err
	}
	summaries := make([]entity.VMStorageSummary, 0, len(clusters))
	for _, cluster := range clusters {
		replicas := vmStorageReplicas(cluster.ChartValues)
		summaries = append(summaries, entity.VMStorageSummary{
			ID:                  cluster.ID,
			DbmClusterID:        cluster.DbmClusterID,
			BkBizID:             cluster.BkBizID,
			ClusterName:         cluster.ClusterName,
			K8sClusterName:      cluster.K8sClusterName,
			Namespace:           cluster.Namespace,
			VMStorageReplicas:   replicas,
			StorageEntryEnabled: vmStorageEntryEnabled(cluster, replicas),
		})
	}
	return summaries, nil
}

func vmStorageReplicas(values string) int {
	var spec struct {
		Components []struct {
			Name     string `json:"componentName"`
			Replicas int    `json:"replicas"`
		} `json:"componentList"`
	}
	if err := json.Unmarshal([]byte(values), &spec); err != nil {
		return 0
	}
	replicas := 0
	for _, component := range spec.Components {
		if component.Name == coreconst.VMStorage {
			if replicas != 0 || component.Replicas <= 0 {
				return 0
			}
			replicas = component.Replicas
		}
	}
	return replicas
}

// 暴露生成的 Service 可能没有组件标签，按完整服务名、实际外部地址和共享 CLB ID 校验。
func vmStorageEntryEnabled(cluster model.VMStorageCluster, replicas int) bool {
	ports := coreutil.VMStorageServicePorts(cluster.ClusterName, replicas)
	if len(ports) == 0 {
		return false
	}
	var sharedID, vip string
	for _, service := range cluster.Services {
		port, ok := ports[service.ServiceName]
		if !ok {
			continue
		}
		var annotations map[string]string
		if err := json.Unmarshal([]byte(service.Annotations), &annotations); err != nil {
			return false
		}
		id, err := coreutil.ExtractVMCLBID(annotations)
		host, valid := strings.CutSuffix(service.ExternalAddrs, ":"+strconv.Itoa(int(port)))
		if err != nil || id == "" || !valid || host == "" || strings.Contains(host, ",") {
			return false
		}
		if sharedID != "" && (id != sharedID || host != vip) {
			return false
		}
		sharedID, vip = id, host
		delete(ports, service.ServiceName)
	}
	return len(ports) == 0
}
