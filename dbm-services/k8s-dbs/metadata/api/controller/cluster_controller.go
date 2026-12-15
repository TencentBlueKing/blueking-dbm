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

package controller

import (
	"fmt"
	"k8s-dbs/common/api"
	commconst "k8s-dbs/common/constant"
	commutil "k8s-dbs/common/util"
	"k8s-dbs/errors"
	"k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/provider"
	"k8s-dbs/metadata/vo/request"
	"k8s-dbs/metadata/vo/response"
	"log/slog"
	"strconv"

	"github.com/gin-gonic/gin"
	"github.com/jinzhu/copier"
)

var topoNameAliasMapping = map[string]map[string]string{
	"victoriametrics": {
		"cluster": "全套服务",
		"select":  "查询服务",
	},
}

// getTopoNameAlias 获取 topo 别名
func getTopoNameAlias(addonType, topoName string) string {
	if innerMap, ok := topoNameAliasMapping[addonType]; ok {
		if alias, ok := innerMap[topoName]; ok {
			return alias
		}
	}
	return ""
}

// ClusterController 负责管理维护存储集群元数据
type ClusterController struct {
	clusterProvider provider.K8sCrdClusterProvider
}

// NewClusterController 创建 ClusterController 实例
func NewClusterController(clusterProvider provider.K8sCrdClusterProvider) *ClusterController {
	return &ClusterController{clusterProvider}
}

// GetClusterTopology 按照 ID 获取集群实例拓扑
func (c *ClusterController) GetClusterTopology(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterTopologyDetail)
	idParam := ctx.Param("id")
	id, err := strconv.ParseUint(idParam, 10, 64)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	clusterTopology, err := c.clusterProvider.FindClusterTopology(id)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	api.SuccessResponse(ctx, clusterTopology, commconst.Success)
}

// respondCluster 根据 ID 查找 cluster 实体，转换为响应并返回
func (c *ClusterController) respondCluster(ctx *gin.Context, id uint64) {
	cluster, err := c.clusterProvider.FindClusterByID(id)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	var data response.K8sCrdClusterResponse
	if err := copier.Copy(&data, cluster); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	data.BkBizTitle = fmt.Sprintf("[%d]%s", data.BkBizID, data.BkBizName)
	data.TopoNameAlias = getTopoNameAlias(data.AddonInfo.AddonType, data.TopoName)
	api.SuccessResponse(ctx, data, commconst.Success)
}

// GetClusterInfoByClusterID 按照 cluster_id（dbm_cluster_id）获取存储集群实例
func (c *ClusterController) GetClusterInfoByClusterID(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterDetailByClusterID)
	clusterIDParam := ctx.Param("cluster_id")
	clusterID, err := strconv.ParseUint(clusterIDParam, 10, 64)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	clusterInfo, err := c.clusterProvider.FindByParams(&entity.ClusterQueryParams{DbmClusterID: clusterID})
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	if clusterInfo == nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError,
			fmt.Errorf("cluster not found with cluster_id %d", clusterID)))
		return
	}
	c.respondCluster(ctx, clusterInfo.ID)
}

// BatchGetClusterInfoByClusterIDs 按 DBM cluster ID 返回完整集群详情。
func (c *ClusterController) BatchGetClusterInfoByClusterIDs(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterBatchByClusterIDs)
	var req request.BatchGetClusterRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.HandleValidationError(ctx, err, &req)
		return
	}
	if len(req.CrdClusterIDs) > 0 && !req.VMStorageOnly {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError,
			fmt.Errorf("crdClusterIds requires vmStorageOnly")))
		return
	}
	if len(req.ClusterIDs)+len(req.CrdClusterIDs) > request.MaxBatchClusterIDs {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError,
			fmt.Errorf("clusterIds must contain at most %d IDs", request.MaxBatchClusterIDs)))
		return
	}
	if req.VMStorageOnly {
		summaries, err := c.clusterProvider.FindVMStorageSummaries(req.ClusterIDs, req.CrdClusterIDs)
		if err != nil {
			api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
			return
		}
		api.SuccessResponse(ctx, summaries, commconst.Success)
		return
	}
	clusters, err := c.clusterProvider.FindByDbmClusterIDs(req.ClusterIDs)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	data := make([]response.K8sCrdClusterResponse, 0, len(clusters))
	if err := copier.Copy(&data, clusters); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	for idx := range data {
		data[idx].BkBizTitle = fmt.Sprintf("[%d]%s", data[idx].BkBizID, data[idx].BkBizName)
		data[idx].TopoNameAlias = getTopoNameAlias(data[idx].AddonInfo.AddonType, data[idx].TopoName)
	}
	api.SuccessResponse(ctx, data, commconst.Success)
}

// respondVMStorageSummaries 统一处理 VM 存储摘要查询。
func (c *ClusterController) respondVMStorageSummaries(ctx *gin.Context, clusterIDs, crdClusterIDs []uint64) {
	summaries, err := c.clusterProvider.FindVMStorageSummaries(clusterIDs, crdClusterIDs)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	api.SuccessResponse(ctx, summaries, commconst.Success)
}

// BatchGetVMStorageSummariesByClusterIDs 批量返回 VM 存储摘要。
func (c *ClusterController) BatchGetVMStorageSummariesByClusterIDs(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaVMStorageBatchByClusterIDs)
	var req request.BatchGetVMStorageRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.HandleValidationError(ctx, err, &req)
		return
	}
	if len(req.ClusterIDs)+len(req.CrdClusterIDs) > request.MaxBatchClusterIDs {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError,
			fmt.Errorf("clusterIds must contain at most %d IDs", request.MaxBatchClusterIDs)))
		return
	}
	c.respondVMStorageSummaries(ctx, req.ClusterIDs, req.CrdClusterIDs)
}

// BatchGetClusterRefsByClusterIDs 按请求顺序返回集群引用，跳过不存在的 DBM cluster ID。
func (c *ClusterController) BatchGetClusterRefsByClusterIDs(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterRefsBatchByClusterIDs)
	var req request.BatchGetClusterRefsRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.HandleValidationError(ctx, err, &req)
		return
	}
	if len(req.ClusterIDs) > request.MaxBatchClusterIDs {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError,
			fmt.Errorf("clusterIds must contain at most %d IDs", request.MaxBatchClusterIDs)))
		return
	}
	clusters, err := c.clusterProvider.FindRefsByDbmClusterIDs(req.ClusterIDs)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	data := make([]response.K8sCrdClusterRefResponse, 0, len(clusters))
	for _, cluster := range clusters {
		data = append(data, response.K8sCrdClusterRefResponse{
			DbmClusterID:   cluster.DbmClusterID,
			ClusterName:    cluster.ClusterName,
			Namespace:      cluster.Namespace,
			K8sClusterName: cluster.K8sClusterConfig.ClusterName,
		})
	}
	api.SuccessResponse(ctx, data, commconst.Success)
}

// GetClusterInfo 按照 ID 获取存储集群实例
func (c *ClusterController) GetClusterInfo(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterDetail)
	idParam := ctx.Param("id")
	id, err := strconv.ParseUint(idParam, 10, 64)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	c.respondCluster(ctx, id)
}

// ListCluster 分页检索集群实例列表
func (c *ClusterController) ListCluster(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaClusterList)
	pagination, err := commutil.BuildPagination(ctx)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	requestParams, err := commutil.BuildClusterListParams(ctx)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	clusterEntities, count, err := c.clusterProvider.ListClusters(requestParams, pagination)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	var data []response.K8sCrdClusterResponse
	if err = copier.Copy(&data, clusterEntities); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	for idx, clusterEntity := range data {
		data[idx].BkBizTitle = fmt.Sprintf("[%d]%s", clusterEntity.BkBizID, clusterEntity.BkBizName)
		data[idx].TopoNameAlias = getTopoNameAlias(clusterEntity.AddonInfo.AddonType, clusterEntity.TopoName)
	}
	var responseData = response.PageResult{
		Count:  count,
		Result: data,
	}
	api.SuccessResponse(ctx, responseData, commconst.Success)
}

// UpdateCluster 外部系统传入参数更新集群元数据
func (c *ClusterController) UpdateCluster(ctx *gin.Context) {
	var req provider.UpdateClusterMetadataRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.HandleValidationError(ctx, err, &req)
		return
	}

	clusterEntity, err := c.clusterProvider.FindByParams(&entity.ClusterQueryParams{
		Namespace:   req.Namespace,
		ClusterName: req.ClusterName,
	})
	if err != nil {
		slog.Error("获取集群失败", "error", err)
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	if clusterEntity == nil {
		notFoundErr := fmt.Errorf("集群不存在 (clusterName=%s, namespace=%s)", req.ClusterName, req.Namespace)
		slog.Error("获取集群失败", "error", notFoundErr)
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, notFoundErr))
		return
	}

	req.ApplyTo(clusterEntity)

	if _, err := c.clusterProvider.UpdateCluster(clusterEntity); err != nil {
		slog.Error("更新集群元数据失败", "error", err)
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.UpdateMetaDataError, err))
		return
	}

	api.SuccessResponse(ctx, nil, "更新集群元数据成功")
}
