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

package metadata

import (
	metacontroller "k8s-dbs/metadata/api/controller"
	routerutil "k8s-dbs/router/util"

	"github.com/gin-gonic/gin"
	"gorm.io/gorm"
)

// BuildClusterMetaRouter clusterMeta 管理路由构建
func BuildClusterMetaRouter(db *gorm.DB, baseRouter *gin.RouterGroup) {
	metaRouter := baseRouter.Group(BasePath)
	registerClusterMetaRoutes(metaRouter.Group("/cluster"), buildClusterController(db))
}

func registerClusterMetaRoutes(
	clusterMetaGroup *gin.RouterGroup,
	clusterMetaController *metacontroller.ClusterController,
) {
	clusterMetaGroup.GET("/:id", clusterMetaController.GetClusterInfo)
	clusterMetaGroup.GET("/dbm/:cluster_id", clusterMetaController.GetClusterInfoByClusterID)
	clusterMetaGroup.POST("/dbm/batch", clusterMetaController.BatchGetClusterInfoByClusterIDs)
	clusterMetaGroup.POST("/dbm/vm-storage/batch", clusterMetaController.BatchGetVMStorageSummariesByClusterIDs)
	clusterMetaGroup.POST("/dbm/refs/batch", clusterMetaController.BatchGetClusterRefsByClusterIDs)
	clusterMetaGroup.GET("/topology/:id", clusterMetaController.GetClusterTopology)
	clusterMetaGroup.GET("/search", clusterMetaController.ListCluster)
	clusterMetaGroup.PATCH("", clusterMetaController.UpdateCluster)
}

// buildClusterController 构建 Cluster Controller
func buildClusterController(db *gorm.DB) *metacontroller.ClusterController {
	clusterMetaProvider := routerutil.BuildClusterMetaProvider(db)
	clusterMetaController := metacontroller.NewClusterController(clusterMetaProvider)
	return clusterMetaController
}

func init() {
	routerutil.RegisterAPIRouterBuilder(BuildClusterMetaRouter)
}
