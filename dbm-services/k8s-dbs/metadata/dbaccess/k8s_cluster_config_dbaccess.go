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
	"context"
	"fmt"
	commconst "k8s-dbs/common/constant"
	"k8s-dbs/common/entity"
	metaentity "k8s-dbs/metadata/entity"
	models "k8s-dbs/metadata/model"
	"sync"

	"github.com/pkg/errors"

	"gorm.io/gorm"
)

// K8sClusterConfigDbAccess 定义 cluster config 元数据的数据库访问接口
type K8sClusterConfigDbAccess interface {
	Create(model *models.K8sClusterConfigModel) (*models.K8sClusterConfigModel, error)
	DeleteByID(id uint64) (uint64, error)
	FindByID(id uint64) (*models.K8sClusterConfigModel, error)
	FindNamesByIDs(ids []uint64) ([]*models.K8sClusterConfigModel, error)
	FindByClusterName(name string) (*models.K8sClusterConfigModel, error)
	Update(model *models.K8sClusterConfigModel) (uint64, error)
	ListByPage(pagination entity.Pagination) ([]models.K8sClusterConfigModel, int64, error)
	FindRegionsByParams(params *metaentity.RegionQueryParams) ([]*models.RegionModel, error)
	ListByLimit(limit int) ([]*models.K8sClusterConfigModel, error)
	ListActive(ctx context.Context) ([]*models.K8sClusterConfigModel, error)
}

// K8sClusterConfigDbAccessImpl K8sClusterConfigDbAccess 的具体实现
type K8sClusterConfigDbAccessImpl struct {
	db *gorm.DB
}

var (
	clusterConfigInstance K8sClusterConfigDbAccess
	clusterConfigOnce     sync.Once
)

// GetK8sClusterConfigDbAccess 获取 K8sClusterConfigDbAccess 单例实例
func GetK8sClusterConfigDbAccess(db *gorm.DB) K8sClusterConfigDbAccess {
	clusterConfigOnce.Do(func() {
		clusterConfigInstance = &K8sClusterConfigDbAccessImpl{db: db}
	})
	if clusterConfigInstance == nil {
		panic("K8sClusterConfigDbAccess instance is nil after initialization")
	}
	return clusterConfigInstance
}

// ListActive 完整读取有效配置，避免将截断结果误判为集群被删除。
func (k *K8sClusterConfigDbAccessImpl) ListActive(ctx context.Context) ([]*models.K8sClusterConfigModel, error) {
	var configs []*models.K8sClusterConfigModel
	if err := k.db.WithContext(ctx).Where("active = ?", true).Order("id ASC").Find(&configs).Error; err != nil {
		return nil, errors.Wrap(err, "failed to list active k8s cluster configurations")
	}
	return configs, nil
}

// ListByLimit limit 查询实现
func (k *K8sClusterConfigDbAccessImpl) ListByLimit(limit int) ([]*models.K8sClusterConfigModel, error) {
	var configModels []*models.K8sClusterConfigModel
	if err := k.db.Limit(limit).Where("active = 1").Find(&configModels).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to list k8s cluster config with limit %d", limit)
	}
	return configModels, nil
}

// FindRegionsByParams 根据参数查找区域列表
func (k *K8sClusterConfigDbAccessImpl) FindRegionsByParams(params *metaentity.RegionQueryParams) (
	[]*models.RegionModel,
	error,
) {
	var regions []*models.RegionModel
	query := k.db.Model(&models.K8sClusterConfigModel{}).
		Select("cluster_name, cluster_alias, is_public, region_name, region_code, vpc_id, provider, bk_biz_id").
		Where("is_public = ?", params.IsPublic)
	// bk_biz_id 为 0 时表示不按业务过滤（兼容历史调用，仅按可见性筛选）
	if params.BkBizID != 0 && !params.IsPublic {
		query = query.Where("bk_biz_id = ?", params.BkBizID)
	}
	if err := query.Find(&regions).Limit(commconst.MaxFetchSize).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to find regions with params %+v", params)
	}
	return regions, nil
}

// FindByClusterName 通过集群名称查找
func (k *K8sClusterConfigDbAccessImpl) FindByClusterName(name string) (*models.K8sClusterConfigModel, error) {
	var model models.K8sClusterConfigModel
	if err := k.db.First(&model, "cluster_name = ?", name).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to find k8s cluster config by cluster name %s", name)
	}
	return &model, nil
}

// Create 创建元数据接口实现
func (k *K8sClusterConfigDbAccessImpl) Create(model *models.K8sClusterConfigModel) (
	*models.K8sClusterConfigModel, error,
) {
	if err := k.db.Create(model).Error; err != nil {
		return nil, errors.Wrapf(err, "failed to create k8s cluster config with model %+v", model)
	}
	return model, nil
}

// DeleteByID 删除元数据接口实现
func (k *K8sClusterConfigDbAccessImpl) DeleteByID(id uint64) (uint64, error) {
	result := k.db.Delete(&models.K8sClusterConfigModel{}, id)
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to delete k8s cluster config with id %d", id)
	}
	return uint64(result.RowsAffected), nil
}

// FindByID 查找元数据接口实现
func (k *K8sClusterConfigDbAccessImpl) FindByID(id uint64) (*models.K8sClusterConfigModel, error) {
	var model models.K8sClusterConfigModel
	result := k.db.First(&model, id)
	if result.Error != nil {
		return nil, errors.Wrapf(result.Error, "failed to find k8s cluster config with id %d", id)
	}
	return &model, nil
}

// FindNamesByIDs 批量读取配置 ID 和集群名称，不加载连接凭证。
func (k *K8sClusterConfigDbAccessImpl) FindNamesByIDs(ids []uint64) ([]*models.K8sClusterConfigModel, error) {
	configs := make([]*models.K8sClusterConfigModel, 0)
	if len(ids) == 0 {
		return configs, nil
	}
	if err := k.db.Select("id, cluster_name").Where("id IN (?)", ids).Find(&configs).Error; err != nil {
		return nil, errors.Wrap(err, "failed to find k8s cluster config names")
	}
	return configs, nil
}

// Update 更新元数据接口实现
func (k *K8sClusterConfigDbAccessImpl) Update(model *models.K8sClusterConfigModel) (uint64, error) {
	result := k.db.Omit("CreatedAt", "CreatedBy").Save(model)
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to update k8s cluster config with model %+v", model)
	}
	return uint64(result.RowsAffected), nil
}

// ListByPage 分页查询元数据接口实现
func (k *K8sClusterConfigDbAccessImpl) ListByPage(_ entity.Pagination) ([]models.K8sClusterConfigModel, int64, error) {
	return nil, 0, fmt.Errorf("not implemented yet")
}
