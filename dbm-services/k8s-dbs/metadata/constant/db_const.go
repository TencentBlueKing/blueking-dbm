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

// Package constant 定义 metadata 模块中使用的常量
package constant

// DefaultFetchSizeStr 列表默认拉取行数

const (
	// TbK8sCrdStorageAddon K8S CRD 存储插件表
	TbK8sCrdStorageAddon = "tb_k8s_crd_storageaddon"
	// TbK8sCrdCluster K8S CRD 集群表
	TbK8sCrdCluster = "tb_k8s_crd_cluster"
	// TbK8sCrdComponent K8S CRD 组件表
	TbK8sCrdComponent = "tb_k8s_crd_component"
	// TbK8sCrdOpsRequest K8S CRD 运维请求表
	TbK8sCrdOpsRequest = "tb_k8s_crd_opsrequest"
	// TbK8sCrdClusterTag K8S CRD 集群标签表
	TbK8sCrdClusterTag = "tb_k8s_crd_cluster_tag"
	// TbK8sClusterConfig K8S 集群配置表
	TbK8sClusterConfig = "tb_k8s_cluster_config"
	// TbClusterRequestRecord 集群请求记录表
	TbClusterRequestRecord = "tb_cluster_request_record"
	// TbK8sClusterService K8S 集群服务表
	TbK8sClusterService = "tb_k8s_cluster_service"
	// TbOperationDefinition 操作定义表
	TbOperationDefinition = "tb_operation_definition"
	// TbComponentOperation 组件操作表
	TbComponentOperation = "tb_component_operation"
	// TbClusterOperation 集群操作表
	TbClusterOperation = "tb_cluster_operation"
	// TbAddonClusterRelease 插件集群发布表
	TbAddonClusterRelease = "tb_addoncluster_release"
	// TbAddonClusterHelmRepo 插件集群 Helm 仓库表
	TbAddonClusterHelmRepo = "tb_addoncluster_helm_repository"
	// TbAddonHelmRepo 插件 Helm 仓库表
	TbAddonHelmRepo = "tb_addon_helm_repository"
	// TbK8sClusterAddons K8S 集群插件表
	TbK8sClusterAddons = "tb_k8s_cluster_addons"
	// TbAddonClusterVersion 插件集群版本表
	TbAddonClusterVersion = "tb_addoncluster_version"
	// TbAddonCategory 插件分类表
	TbAddonCategory = "tb_addon_category"
	// TbAddonType 插件类型表
	TbAddonType = "tb_addon_type"
	// TbAddonTopology 插件拓扑表
	TbAddonTopology = "tb_addon_topology"
	// TbAddonSpecPlan 存储套餐配置表
	TbAddonSpecPlan = "tb_addon_spec_plan"
	// TbComponentSpecPlan 存储套餐组件配置表
	TbComponentSpecPlan = "tb_component_spec_plan"
	// TbVMClusterBinding VM 集群绑定关系表
	TbVMClusterBinding = "tb_vm_cluster_binding"
	// TbAuthUserRole 用户角色表
	TbAuthUserRole = "bkdata_basic.auth_user_role"
)
