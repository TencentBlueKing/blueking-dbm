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

package dbaccess

import (
	"k8s-dbs/common/entity"
	coreconst "k8s-dbs/core/constant"
	"k8s-dbs/metadata/constant"
	metaentity "k8s-dbs/metadata/entity"
	models "k8s-dbs/metadata/model"
	"sync"

	"github.com/pkg/errors"
	corev1 "k8s.io/api/core/v1"

	"gorm.io/gorm"
)

// K8sCrdClusterDbAccess 定义 cluster 元数据的数据库访问接口
type K8sCrdClusterDbAccess interface {
	Create(model *models.K8sCrdClusterModel) (*models.K8sCrdClusterModel, error)
	DeleteByID(id uint64) (uint64, error)
	FindByID(id uint64) (*models.K8sCrdClusterModel, error)
	FindByDbmClusterIDs(clusterIDs []uint64) ([]*models.K8sCrdClusterModel, error)
	FindVMStorageClusters(clusterIDs, crdClusterIDs []uint64) ([]models.VMStorageCluster, error)
	// FindRefsByDbmClusterIDs 仅查询 ID、DbmClusterID、ClusterName、Namespace 和 K8sClusterConfigID。
	FindRefsByDbmClusterIDs(clusterIDs []uint64) ([]*models.K8sCrdClusterModel, error)
	FindByParams(params *metaentity.ClusterQueryParams) (*models.K8sCrdClusterModel, error)
	Update(model *models.K8sCrdClusterModel) (uint64, error)
	ListByPage(params *metaentity.ClusterQueryParams, pagination *entity.Pagination) (
		[]*models.K8sCrdClusterModel, uint64, error)
	ListActiveByPage(params *metaentity.ClusterQueryParams, pagination *entity.Pagination) (
		[]*models.K8sCrdClusterModel, uint64, error)
	ListByDbmClusterIDZero() ([]*models.K8sCrdClusterModel, error)
	ListUnSyncedByFilters(k8sClusterConfigID uint64, namespace string, clusterNames []string) (
		[]*models.K8sCrdClusterModel, error)
}

// K8sCrdClusterDbAccessImpl K8sCrdClusterDbAccess 的具体实现
type K8sCrdClusterDbAccessImpl struct {
	db *gorm.DB
}

var (
	clusterInstance K8sCrdClusterDbAccess
	clusterOnce     sync.Once
)

// GetClusterDbAccess 获取 K8sCrdClusterDbAccess 单例实例
func GetClusterDbAccess(db *gorm.DB) K8sCrdClusterDbAccess {
	clusterOnce.Do(func() {
		clusterInstance = &K8sCrdClusterDbAccessImpl{db: db}
	})
	if clusterInstance == nil {
		panic("K8sCrdClusterDbAccess instance is nil after initialization")
	}
	return clusterInstance
}

// Create 创建 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) Create(model *models.K8sCrdClusterModel) (*models.K8sCrdClusterModel, error) {
	if err := k.db.Create(model).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to create cluster with model %+v", model)
	}
	return model, nil
}

// DeleteByID 删除 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) DeleteByID(id uint64) (uint64, error) {
	result := k.db.Delete(&models.K8sCrdClusterModel{}, id)
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to delete cluster with id %d", id)
	}
	return uint64(result.RowsAffected), nil
}

// FindByID 根据 ID 查找 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) FindByID(id uint64) (*models.K8sCrdClusterModel, error) {
	var cluster models.K8sCrdClusterModel
	result := k.db.First(&cluster, id)
	if errors.Is(result.Error, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if result.Error != nil {
		return nil, errors.Wrapf(result.Error, "failed to find cluster with id %d", id)
	}
	return &cluster, nil
}

// FindByDbmClusterIDs 根据 DBM cluster ID 批量读取完整集群元数据。
func (k *K8sCrdClusterDbAccessImpl) FindByDbmClusterIDs(clusterIDs []uint64) (
	[]*models.K8sCrdClusterModel, error,
) {
	clusters := make([]*models.K8sCrdClusterModel, 0)
	if len(clusterIDs) == 0 {
		return clusters, nil
	}
	if err := k.db.Where("dbm_cluster_id IN (?)", clusterIDs).Order("id").Find(&clusters).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to find clusters with dbm cluster IDs %v", clusterIDs)
	}
	return clusters, nil
}

// FindRefsByDbmClusterIDs 根据 DBM cluster ID 批量查找集群标识及展示字段，按内部 ID 升序返回。
func (k *K8sCrdClusterDbAccessImpl) FindRefsByDbmClusterIDs(clusterIDs []uint64) (
	[]*models.K8sCrdClusterModel, error,
) {
	clusters := make([]*models.K8sCrdClusterModel, 0)
	if len(clusterIDs) == 0 {
		return clusters, nil
	}
	if err := k.db.Select("id, dbm_cluster_id, cluster_name, namespace, k8s_cluster_config_id").
		Where("dbm_cluster_id IN (?)", clusterIDs).Order("id").Find(&clusters).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to find clusters with dbm cluster IDs %v", clusterIDs)
	}
	return clusters, nil
}

// FindVMStorageClusters 按发布的完整身份关联规格，再按 CRD 集群 ID 一次加载所有 CLB Service。
func (k *K8sCrdClusterDbAccessImpl) FindVMStorageClusters(
	clusterIDs, crdClusterIDs []uint64,
) ([]models.VMStorageCluster, error) {
	var clusters []models.VMStorageCluster
	query := k.db.Table(constant.TbK8sCrdCluster+" AS c").
		Select("c.id, c.dbm_cluster_id, c.bk_biz_id, c.cluster_name, c.namespace, "+
			"cfg.cluster_name AS k8s_cluster_name, r.chart_values").
		Joins("JOIN "+constant.TbK8sCrdStorageAddon+" AS a ON a.id = c.addon_id").
		Joins("JOIN "+constant.TbK8sClusterConfig+" AS cfg ON cfg.id = c.k8s_cluster_config_id").
		Joins("LEFT JOIN "+constant.TbAddonClusterRelease+" AS r ON r.k8s_cluster_config_id = c.k8s_cluster_config_id "+
			"AND r.namespace = c.namespace AND r.release_name = c.cluster_name").
		Where("a.addon_type = ? AND c.topo_name = ?", coreconst.Victoriametrics, coreconst.VMClusterTopo)
	if len(crdClusterIDs) > 0 {
		query = query.Where("c.id IN ?", crdClusterIDs)
	} else {
		query = query.Where("c.dbm_cluster_id IN ?", clusterIDs)
	}
	err := query.Preload("Services", func(db *gorm.DB) *gorm.DB {
		return db.Select("crd_cluster_id, service_name, external_addrs, annotations").
			Where("service_type = ?", corev1.ServiceTypeLoadBalancer)
	}).Find(&clusters).Error
	return clusters, errors.Wrap(err, "failed to batch find VM storage clusters")
}

// FindByParams 根据参数查找 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) FindByParams(params *metaentity.ClusterQueryParams) (
	*models.K8sCrdClusterModel,
	error,
) {
	var cluster models.K8sCrdClusterModel
	query := k.db.Where(&models.K8sCrdClusterModel{})
	if params.K8sClusterConfigID > 0 {
		query = query.Where("k8s_cluster_config_id = ?", params.K8sClusterConfigID)
	}
	if params.Namespace != "" {
		query = query.Where("namespace = ?", params.Namespace)
	}
	if params.ClusterName != "" {
		query = query.Where("cluster_name = ?", params.ClusterName)
	}
	if len(params.BkBizIDs) > 0 {
		query = query.Where("bk_biz_id in (?)", params.BkBizIDs)
	}
	if len(params.AddonTypes) > 0 {
		subQuery := k.db.Model(&models.K8sCrdStorageAddonModel{}).
			Select("id").
			Where("addon_type in (?)", params.AddonTypes)
		query = query.Where("addon_id in (?)", subQuery)
	}
	if params.DbmClusterID > 0 {
		query = query.Where("dbm_cluster_id = ?", params.DbmClusterID)
	}
	result := query.First(&cluster)
	if errors.Is(result.Error, gorm.ErrRecordNotFound) {
		return nil, nil
	}
	if result.Error != nil {
		return nil, errors.Wrapf(result.Error, "failed to find cluster with params %+v", params)
	}
	return &cluster, nil
}

// Update 更新 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) Update(model *models.K8sCrdClusterModel) (uint64, error) {
	result := k.db.Model(model).Where("id = ?", model.ID).
		Omit("CreatedAt", "CreatedBy").
		Updates(model)
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to update cluster with model %+v", model)
	}
	return uint64(result.RowsAffected), nil
}

// ListByPage 分页查询 cluster 元数据接口实现
func (k *K8sCrdClusterDbAccessImpl) ListByPage(
	params *metaentity.ClusterQueryParams,
	pagination *entity.Pagination,
) ([]*models.K8sCrdClusterModel, uint64, error) {
	var clusterModels []*models.K8sCrdClusterModel
	var count int64
	query := k.db.Model(&models.K8sCrdClusterModel{})
	if len(params.Creators) > 0 {
		query = query.Where("created_by in (?)", params.Creators)
	}
	if len(params.Updaters) > 0 {
		query = query.Where("updated_by in (?)", params.Updaters)
	}
	if params.ClusterName != "" {
		query = query.Where("cluster_name like ?", "%"+params.ClusterName+"%")
	}
	if params.ClusterAlias != "" {
		query = query.Where("cluster_alias like ?", "%"+params.ClusterAlias+"%")
	}
	if params.BkBizName != "" {
		query = query.Where("bk_biz_name like ?", "%"+params.BkBizName+"%")
	}
	if len(params.BkBizIDs) > 0 {
		query = query.Where("bk_biz_id in (?)", params.BkBizIDs)
	}
	if params.Namespace != "" {
		query = query.Where("namespace = ?", params.Namespace)
	}
	if len(params.AddonTypes) > 0 {
		subQuery := k.db.Model(&models.K8sCrdStorageAddonModel{}).
			Select("id").
			Where("addon_type in (?)", params.AddonTypes)
		query = query.Where("addon_id in (?)", subQuery)
	}

	if err := query.Count(&count).Error; err != nil {
		return nil, 0, errors.Wrapf(err, "failed to count cluster with pagination %+v", pagination)
	}
	offset := (pagination.Page - 1) * pagination.Limit
	if err := query.
		Offset(offset).
		Limit(pagination.Limit).
		Order("created_at DESC").
		Find(&clusterModels).
		Error; err != nil {
		return nil, 0, errors.Wrapf(err, "failed to list cluster with pagination %+v", pagination)
	}

	return clusterModels, uint64(count), nil
}

// ListByDbmClusterIDZero 查询所有 dbm_cluster_id 为 0 或 NULL 的集群（未同步到 DBM 的存量集群）
func (k *K8sCrdClusterDbAccessImpl) ListByDbmClusterIDZero() ([]*models.K8sCrdClusterModel, error) {
	var clusterModels []*models.K8sCrdClusterModel
	result := k.db.Where("dbm_cluster_id = 0 OR dbm_cluster_id IS NULL").Find(&clusterModels)
	if result.Error != nil {
		return nil, errors.Wrap(result.Error, "failed to list clusters with dbm_cluster_id = 0")
	}
	return clusterModels, nil
}

// ListUnSyncedByFilters 查询未同步到 DBM 的集群，支持按 K8s 集群、namespace、集群名过滤
func (k *K8sCrdClusterDbAccessImpl) ListUnSyncedByFilters(
	k8sClusterConfigID uint64, namespace string, clusterNames []string,
) ([]*models.K8sCrdClusterModel, error) {
	var clusterModels []*models.K8sCrdClusterModel
	query := k.db.Where("dbm_cluster_id = 0 OR dbm_cluster_id IS NULL")
	if k8sClusterConfigID > 0 {
		query = query.Where("k8s_cluster_config_id = ?", k8sClusterConfigID)
	}
	if namespace != "" {
		query = query.Where("namespace = ?", namespace)
	}
	if len(clusterNames) > 0 {
		query = query.Where("cluster_name IN (?)", clusterNames)
	}
	result := query.Find(&clusterModels)
	if result.Error != nil {
		return nil, errors.Wrap(result.Error, "failed to list unsynced clusters by filters")
	}
	return clusterModels, nil
}

// ListActiveByPage 查找激活状态的集群列表
func (k *K8sCrdClusterDbAccessImpl) ListActiveByPage(
	params *metaentity.ClusterQueryParams,
	pagination *entity.Pagination,
) ([]*models.K8sCrdClusterModel, uint64, error) {
	var clusterModels []*models.K8sCrdClusterModel
	var count int64

	// 构建 join 查询：cluster -> storage_addon -> addon_type
	query := k.db.
		Model(&models.K8sCrdClusterModel{}).
		Joins("JOIN tb_k8s_crd_storageaddon ON tb_k8s_crd_cluster.addon_id = tb_k8s_crd_storageaddon.id").
		Joins("JOIN tb_addon_type " +
			"ON tb_k8s_crd_storageaddon.addon_type = tb_addon_type.type_name AND tb_addon_type.active = 1")

	// 复用 ListByPage 的参数过滤逻辑
	if len(params.Creators) > 0 {
		query = query.Where("tb_k8s_crd_cluster.created_by in (?)", params.Creators)
	}
	if len(params.Updaters) > 0 {
		query = query.Where("tb_k8s_crd_cluster.updated_by in (?)", params.Updaters)
	}
	if params.ClusterName != "" {
		query = query.Where("tb_k8s_crd_cluster.cluster_name like ?", "%"+params.ClusterName+"%")
	}
	if params.ClusterAlias != "" {
		query = query.Where("tb_k8s_crd_cluster.cluster_alias like ?", "%"+params.ClusterAlias+"%")
	}
	if params.BkBizName != "" {
		query = query.Where("tb_k8s_crd_cluster.bk_biz_name like ?", "%"+params.BkBizName+"%")
	}
	if len(params.BkBizIDs) > 0 {
		query = query.Where("tb_k8s_crd_cluster.bk_biz_id in (?)", params.BkBizIDs)
	}
	if params.Namespace != "" {
		query = query.Where("tb_k8s_crd_cluster.namespace = ?", params.Namespace)
	}
	if len(params.AddonTypes) > 0 {
		query = query.Where("tb_k8s_crd_storageaddon.addon_type in (?)", params.AddonTypes)
	}

	if err := query.Count(&count).Error; err != nil {
		return nil, 0, errors.Wrapf(err, "failed to count active cluster with pagination %+v", pagination)
	}
	offset := (pagination.Page - 1) * pagination.Limit
	if err := query.
		Offset(offset).
		Limit(pagination.Limit).
		Order("tb_k8s_crd_cluster.created_at DESC").
		Find(&clusterModels).
		Error; err != nil {
		return nil, 0, errors.Wrapf(err, "failed to list active cluster with pagination %+v", pagination)
	}

	return clusterModels, uint64(count), nil
}
