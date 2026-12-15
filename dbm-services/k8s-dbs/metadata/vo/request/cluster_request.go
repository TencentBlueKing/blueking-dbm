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

package request

import commtypes "k8s-dbs/common/types"

// MaxBatchClusterIDs 批量查询集群时允许传入的最大 ID 数量
const MaxBatchClusterIDs = 100

// BatchGetClusterRequest 批量查询完整集群详情
type BatchGetClusterRequest struct {
	ClusterIDs []uint64 `json:"clusterIds" binding:"required_without=CrdClusterIDs,omitempty,min=1,dive,gt=0"`
	// 绑定关系使用 DBS 主键，仅在查询 VM 存储摘要时支持，与 DBM ID 互斥。
	CrdClusterIDs []uint64 `json:"crdClusterIds" binding:"excluded_with=ClusterIDs,omitempty,min=1,dive,gt=0"`
	VMStorageOnly bool     `json:"vmStorageOnly"`
}

// BatchGetVMStorageRequest 批量查询 VM 存储摘要。
// clusterIds 使用 DBM 集群 ID，crdClusterIds 使用 DBS 元数据主键，两者互斥。
type BatchGetVMStorageRequest struct {
	ClusterIDs    []uint64 `json:"clusterIds" binding:"required_without=CrdClusterIDs,omitempty,min=1,dive,gt=0"`
	CrdClusterIDs []uint64 `json:"crdClusterIds" binding:"excluded_with=ClusterIDs,omitempty,min=1,dive,gt=0"`
}

// BatchGetClusterRefsRequest 仅按 DBM cluster ID 批量查询集群引用。
type BatchGetClusterRefsRequest struct {
	ClusterIDs []uint64 `json:"clusterIds" binding:"required,min=1,dive,gt=0"`
}

// K8sCrdClusterRequest represents the request data structure of cluster meta.
type K8sCrdClusterRequest struct {
	AddonID             uint64                 `json:"addonId" binding:"required"`
	AddonClusterVersion string                 `json:"addonClusterVersion"`
	ServiceVersion      string                 `json:"serviceVersion"`
	K8sClusterConfigID  uint64                 `json:"k8sClusterConfigId" binding:"required"`
	RequestID           string                 `json:"requestId" binding:"required"`
	ClusterName         string                 `json:"clusterName" binding:"required"`
	ClusterAlias        string                 `json:"clusterAlias"`
	Namespace           string                 `json:"namespace"`
	BkBizID             uint64                 `json:"bkBizId"`
	BkBizName           string                 `json:"bkBizName"`
	BkAppAbbr           string                 `json:"bkAppAbbr"`
	BkAppCode           string                 `json:"bkAppCode"`
	Description         string                 `json:"description" binding:"required"`
	CreatedBy           string                 `json:"createdBy" binding:"required"`
	CreatedAt           commtypes.JSONDatetime `json:"createdAt"`
	UpdatedBy           string                 `json:"updatedBy"`
	UpdatedAt           commtypes.JSONDatetime `json:"updatedAt"`
}
