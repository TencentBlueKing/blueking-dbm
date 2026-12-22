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
	"context"
	"k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	metamodel "k8s-dbs/metadata/model"
	"sync"

	"github.com/pkg/errors"

	"github.com/jinzhu/copier"
)

// K8sClusterConfigProvider 定义 cluster config 业务逻辑层访问接口
type K8sClusterConfigProvider interface {
	CreateConfig(entity *metaentity.K8sClusterConfigEntity) (*metaentity.K8sClusterConfigEntity, error)
	DeleteConfigByID(id uint64) (uint64, error)
	FindConfigByID(id uint64) (*metaentity.K8sClusterConfigEntity, error)
	FindConfigByName(name string) (*metaentity.K8sClusterConfigEntity, error)
	UpdateConfig(entity *metaentity.K8sClusterConfigEntity) (uint64, error)
	GetRegionsByVisibility(isPublic bool, bkBizID int) ([]*metaentity.RegionEntity, error)
	ListConfigsByLimit(limit int) ([]*metaentity.K8sClusterConfigEntity, error)
	ListActiveConfigs(ctx context.Context) ([]*metaentity.K8sClusterConfigEntity, error)
}

// K8sClusterConfigProviderImpl K8sClusterConfigProvider 具体实现
type K8sClusterConfigProviderImpl struct {
	dbAccess dbaccess.K8sClusterConfigDbAccess
}

var (
	k8sClusterConfigInstance K8sClusterConfigProvider
	k8sClusterConfigOnce     sync.Once
)

// GetK8sClusterConfigProvider 获取 K8sClusterConfigProvider 单例实例
func GetK8sClusterConfigProvider(dbAccess dbaccess.K8sClusterConfigDbAccess) K8sClusterConfigProvider {
	k8sClusterConfigOnce.Do(func() {
		k8sClusterConfigInstance = &K8sClusterConfigProviderImpl{dbAccess: dbAccess}
	})
	if k8sClusterConfigInstance == nil {
		panic("K8sClusterConfigProvider instance is nil after initialization")
	}
	return k8sClusterConfigInstance
}

// ListActiveConfigs 完整读取有效 K8s 集群配置。
func (k *K8sClusterConfigProviderImpl) ListActiveConfigs(ctx context.Context) (
	[]*metaentity.K8sClusterConfigEntity,
	error,
) {
	configs, err := k.dbAccess.ListActive(ctx)
	if err != nil {
		return nil, errors.Wrap(err, "failed to list active k8s cluster configurations")
	}
	var entities []*metaentity.K8sClusterConfigEntity
	if err := copier.Copy(&entities, configs); err != nil {
		return nil, errors.Wrap(err, "failed to copy k8s cluster configurations")
	}
	return entities, nil
}

// ListConfigsByLimit list 查询实现
func (k *K8sClusterConfigProviderImpl) ListConfigsByLimit(limit int) ([]*metaentity.K8sClusterConfigEntity, error) {
	configModels, err := k.dbAccess.ListByLimit(limit)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to list k8s cluster config with limit %d", limit)
	}
	var configEntities []*metaentity.K8sClusterConfigEntity
	if err = copier.Copy(&configEntities, configModels); err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}

	return configEntities, nil
}

// GetRegionsByVisibility 根据可访问性（公有/私有）以及业务 ID 筛选并返回符合条件的区域列表。
func (k *K8sClusterConfigProviderImpl) GetRegionsByVisibility(
	isPublic bool,
	bkBizID int,
) ([]*metaentity.RegionEntity, error) {
	params := &metaentity.RegionQueryParams{
		IsPublic: isPublic,
		BkBizID:  bkBizID,
	}
	regionModels, err := k.dbAccess.FindRegionsByParams(params)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to find regions with public visibility: %v", params)
	}
	var regions []*metaentity.RegionEntity
	if err = copier.Copy(&regions, regionModels); err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}
	return regions, nil
}

// CreateConfig 创建 k8s cluster config
func (k *K8sClusterConfigProviderImpl) CreateConfig(entity *metaentity.K8sClusterConfigEntity) (
	*metaentity.K8sClusterConfigEntity, error,
) {
	configModel := metamodel.K8sClusterConfigModel{}
	err := copier.Copy(&configModel, entity)
	if err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}
	createdModel, err := k.dbAccess.Create(&configModel)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to create cluster config with entity: %+v", entity)
	}
	configEntity := metaentity.K8sClusterConfigEntity{}
	if err = copier.Copy(&configEntity, createdModel); err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}
	return &configEntity, nil
}

// DeleteConfigByID 删除 k8s cluster config
func (k *K8sClusterConfigProviderImpl) DeleteConfigByID(id uint64) (uint64, error) {
	return k.dbAccess.DeleteByID(id)
}

// FindConfigByID 根据 ID 查找 k8s cluster config
func (k *K8sClusterConfigProviderImpl) FindConfigByID(id uint64) (*metaentity.K8sClusterConfigEntity, error) {
	configModel, err := k.dbAccess.FindByID(id)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to find cluster config with id: %d", id)
	}

	configEntity := metaentity.K8sClusterConfigEntity{}
	if err = copier.Copy(&configEntity, configModel); err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}

	return &configEntity, nil
}

// FindConfigByName 根据 Params 查找 k8s cluster config
func (k *K8sClusterConfigProviderImpl) FindConfigByName(name string) (*metaentity.K8sClusterConfigEntity, error) {
	configModel, err := k.dbAccess.FindByClusterName(name)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to find cluster config with k8s cluster name: %s", name)
	}
	clusterEntity := metaentity.K8sClusterConfigEntity{}
	if err = copier.Copy(&clusterEntity, configModel); err != nil {
		return nil, errors.Wrap(err, "failed to copy")
	}
	return &clusterEntity, nil
}

// UpdateConfig 更新 k8s cluster config
func (k *K8sClusterConfigProviderImpl) UpdateConfig(entity *metaentity.K8sClusterConfigEntity) (uint64, error) {
	configModel := metamodel.K8sClusterConfigModel{}
	err := copier.Copy(&configModel, entity)
	if err != nil {
		return 0, errors.Wrap(err, "failed to copy")
	}
	rows, err := k.dbAccess.Update(&configModel)
	if err != nil {
		return 0, errors.Wrapf(err, "failed to update cluster config with entity: %+v", entity)
	}
	return rows, nil
}
