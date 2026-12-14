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

package entity

import "time"

// ClusterQueryParams cluster 元数据查询参数
type ClusterQueryParams struct {
	ID                  uint64   `gorm:"column:id"`
	AddonID             uint64   `gorm:"column:addon_id"`
	AddonTypes          []string `json:"addonTypes"`
	AddonClusterVersion string   `gorm:"column:addoncluster_version"`
	TopoName            string   `gorm:"column:topo_name" json:"topoName"`
	K8sClusterConfigID  uint64   `gorm:"column:k8s_cluster_config_id" json:"k8sClusterConfigId"`
	ClusterName         string   `gorm:"column:cluster_name" json:"clusterName"`
	ClusterAlias        string   `gorm:"column:cluster_alias" json:"clusterAlias"`
	Namespace           string   `gorm:"column:namespace" json:"namespace"`
	BkBizIDs            []uint64 `json:"bkBizIDs"`
	BkBizName           string   `gorm:"column:bk_biz_name" json:"bkBizName"`
	BkAppAbbr           string   `gorm:"column:bk_app_abbr" json:"bkAppAbbr"`
	BkAppCode           string   `gorm:"column:bk_app_code" json:"bkAppCode"`
	DbmClusterID        uint64   `gorm:"column:dbm_cluster_id" json:"dbmClusterId"`
	Status              string   `gorm:"column:status" json:"status"`
	Creators            []string `json:"creators"`
	Updaters            []string `json:"updaters"`
}

// ClusterRequestQueryParams cluster 操作元数据查询参数
type ClusterRequestQueryParams struct {
	ID             uint64    `gorm:"column:id" json:"id"`
	RequestID      string    `gorm:"column:request_id" json:"requestId"`
	K8sClusterName string    `gorm:"column:k8s_cluster_name" json:"k8sClusterName"`
	ClusterNames   []string  `json:"clusterNames"`
	NameSpace      string    `gorm:"column:namespace" json:"namespace"`
	RequestTypes   []string  `json:"requestTypes"`
	RequestParams  string    `gorm:"column:request_params" json:"requestParams"`
	TicketID       *uint64   `gorm:"column:ticket_id" json:"ticketId"`
	Creators       []string  `json:"creators"`
	StartTime      time.Time `json:"startTime"`
	EndTime        time.Time `json:"endTime"`
}

// UpdateClusterRequestParams 更新 ticket_id 时的查询参数（字符串版本）
type UpdateClusterRequestParams struct {
	ClusterName    string `json:"clusterName"`
	K8sClusterName string `json:"k8sClusterName"`
	NameSpace      string `json:"nameSpace"`
	RequestType    string `json:"requestType"`
}

// AddonQueryParams addon 插件元数据查询参数
type AddonQueryParams struct {
	ID                   uint64 `gorm:"column:id" json:"id"`
	AddonName            string `gorm:"column:addon_name" json:"addonName"`
	AddonCategory        string `gorm:"column:addon_category" json:"addonCategory"`
	AddonType            string `gorm:"column:addon_type" json:"addonType"`
	AddonVersion         string `gorm:"column:addon_version" json:"addonVersion"`
	Topologies           string `gorm:"column:topologies" json:"topologies"`
	RecommendedVersion   string `gorm:"column:recommended_version" json:"recommendedVersion"`
	SupportedVersions    string `gorm:"column:supported_versions" json:"supportedVersions"`
	RecommendedAcVersion string `gorm:"column:recommended_addoncluster_version" json:"recommendedAcVersion"`
	SupportedAcVersions  string `gorm:"column:supported_addoncluster_versions" json:"supportedAcVersions"`
	Releases             string `gorm:"column:releases" json:"releases"`
	Active               bool   `gorm:"column:active" json:"active"`
	CreatedBy            string `gorm:"size:50;not null;column:created_by" json:"createdBy"`
	UpdatedBy            string `gorm:"size:50;not null;column:updated_by" json:"updatedBy"`
}

// K8sClusterAddonQueryParams K8s 集群插件元数据查询参数
type K8sClusterAddonQueryParams struct {
	ID             uint64 `gorm:"column:id" json:"id"`
	AddonID        uint64 `gorm:"column:addon_id" json:"addonId"`
	K8sClusterName string `gorm:"column:k8s_cluster_name;" json:"k8sClusterName"`
	CreatedBy      string `gorm:"column:created_by" json:"createdBy"`
	UpdatedBy      string `gorm:"column:updated_by" json:"updatedBy"`
}

// HelmRepoQueryParams helm 仓库查询参数
type HelmRepoQueryParams struct {
	ID             int64  `gorm:"column:id" json:"id"`
	RepoName       string `gorm:"column:repo_name" json:"repoName"`
	RepoRepository string `gorm:"column:repo_repository" json:"repoRepository"`
	RepoUsername   string `gorm:"column:repo_username" json:"repoUsername"`
	RepoPassword   string `gorm:"column:repo_password" json:"repoPassword"`
	ChartName      string `gorm:"column:chart_name" json:"chartName"`
	ChartVersion   string `gorm:"column:chart_version" json:"chartVersion"`
	CreatedBy      string `gorm:"column:created_by" json:"createdBy"`
	UpdatedBy      string `gorm:"column:updated_by" json:"updatedBy"`
}

// ClusterReleaseQueryParams cluster release 元数据查询参数
type ClusterReleaseQueryParams struct {
	ID                 int64  `gorm:"column:id" json:"id"`
	RepoName           string `gorm:"column:repo_name" json:"repoName"`
	RepoRepository     string `gorm:"column:repo_repository" json:"repoRepository"`
	ChartVersion       string `gorm:"column:chart_version" json:"chartVersion"`
	ChartName          string `gorm:"column:chart_name" json:"chartName"`
	Namespace          string `gorm:"column:namespace" json:"namespace"`
	K8sClusterConfigID uint64 `gorm:"column:k8s_cluster_config_id" json:"k8sClusterConfigId"`
	ReleaseName        string `gorm:"column:release_name" json:"releaseName"`
	ChartValues        string `gorm:"column:chart_values" json:"chartValues"`
	CreatedBy          string `gorm:"column:created_by" json:"createdBy"`
	UpdatedBy          string `gorm:"column:updated_by" json:"updatedBy"`
}

// RegionQueryParams region 元数据查询参数
type RegionQueryParams struct {
	IsPublic   bool   `gorm:"type:tinyint(1);not null;default:1;column:is_public" json:"isPublic"`
	BkBizID    int    `gorm:"column:bk_biz_id;type:int(11)" json:"bkBizId"`
	RegionName string `gorm:"column:region_name;type:varchar(32);not null" json:"regionName"`
	RegionCode string `gorm:"column:region_code;type:varchar(32);not null" json:"regionCode"`
	Provider   string `gorm:"column:provider;type:varchar(32);not null" json:"provider"`
}

// AddonVersionQueryParams addon 版本查询参数
type AddonVersionQueryParams struct {
	AddonCategory string `gorm:"column:addon_category" json:"addonCategory"`
	AddonType     string `gorm:"column:addon_type" json:"addonType"`
}

// AddonTopologyQueryParams addon topology 查询参数
type AddonTopologyQueryParams struct {
	AddonCategory string `gorm:"column:addon_category" json:"addonCategory"`
	AddonType     string `gorm:"column:addon_type" json:"addonType"`
	AddonVersion  string `gorm:"column:addon_version" json:"addonVersion"`
	TopologyName  string `gorm:"column:topology_name" json:"topologyName"`
}

// OpsRequestQueryParams opsRequest 查询参数
type OpsRequestQueryParams struct {
	ID                 uint64 `gorm:"primaryKey;autoIncrement;column:id" json:"id"`
	CrdClusterID       uint64 `gorm:"not null;column:crd_cluster_id" json:"crdClusterId"`
	K8sClusterConfigID uint64 `gorm:"not null;column:k8s_cluster_config_id" json:"k8sClusterConfigId"`
	RequestID          string `gorm:"not null;column:request_id" json:"requestId"`
	OpsRequestName     string `gorm:"size:32;not null;column:opsrequest_name" json:"opsrequestName"`
	OpsRequestType     string `gorm:"size:32;column:opsrequest_type" json:"opsrequestType"`
	Status             string `gorm:"size:100;column:status" json:"status"`
}

// ComponentQueryParams component 查询参数
type ComponentQueryParams struct {
	ID            uint64 `gorm:"primaryKey;autoIncrement;column:id" json:"id"`
	CrdClusterID  uint64 `gorm:"not null;column:crd_cluster_id" json:"crdClusterId"`
	ComponentName string `gorm:"size:32;not null;column:component_name" json:"componentName"`
	Status        string `gorm:"size:100;column:status" json:"status"`
}

// AuthUserRoleQueryParams user role 关联查询参数
type AuthUserRoleQueryParams struct {
	UserID string `gorm:"size:64;column:user_id" json:"userId"`
	RoleID string `gorm:"size:64;column:role_id" json:"roleId"`
}

// AddonSpecPlanQueryParams addon spec plan 查询参数
type AddonSpecPlanQueryParams struct {
	ID            uint64 `gorm:"column:id" json:"id"`
	AddonID       uint64 `gorm:"column:addon_id" json:"addonId"`
	AddonTopology string `gorm:"column:addon_topology" json:"addonTopology"`
	SpecLevel     string `gorm:"column:spec_level" json:"specLevel"`
}

// VMClusterBindingQueryParams VM 绑定查询，nil 表示未指定该端。
type VMClusterBindingQueryParams struct {
	SelectClusterID  *uint64 `json:"selectClusterId"`
	StorageClusterID *uint64 `json:"storageClusterId"`
}

// ComponentSpecPlanQueryParams component spec plan 查询参数
type ComponentSpecPlanQueryParams struct {
	ID              uint64 `gorm:"column:id" json:"id"`
	AddonSpecPlanID uint64 `gorm:"column:addon_spec_plan_id" json:"addonSpecPlanId"`
	ComponentName   string `gorm:"column:component_name" json:"componentName"`
}
