package provider

import (
	commentity "k8s-dbs/common/entity"
	"k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	metamodel "k8s-dbs/metadata/model"
	"strings"
	"sync"
	"unicode/utf8"

	"github.com/jinzhu/copier"
	"github.com/pkg/errors"
	"gorm.io/gorm"
)

// VMClusterBindingProvider VM 绑定关系业务接口。
type VMClusterBindingProvider interface {
	CreateBinding(ctx *commentity.DbsContext, entity *metaentity.VMClusterBindingEntity) (
		*metaentity.VMClusterBindingEntity, error)
	Unbind(selectID, storageID uint64) (uint64, error)
	DeleteBySelectClusterID(selectID uint64) (uint64, error)
	ListBindings(params *metaentity.VMClusterBindingQueryParams, pagination *commentity.Pagination) (
		[]*metaentity.VMClusterBindingEntity, uint64, error)
}

// VMClusterBindingProviderImpl VM 绑定关系业务实现。
type VMClusterBindingProviderImpl struct {
	dbAccess        dbaccess.VMClusterBindingDbAccess
	clusterDbAccess dbaccess.K8sCrdClusterDbAccess
	addonDbAccess   dbaccess.K8sCrdStorageAddonDbAccess
}

var (
	vmClusterBindingInstance VMClusterBindingProvider
	vmClusterBindingOnce     sync.Once
)

// GetVMClusterBindingProvider 获取 VM 绑定关系业务单例。
func GetVMClusterBindingProvider(
	bindings dbaccess.VMClusterBindingDbAccess,
	clusters dbaccess.K8sCrdClusterDbAccess,
	addons dbaccess.K8sCrdStorageAddonDbAccess,
) VMClusterBindingProvider {
	vmClusterBindingOnce.Do(func() {
		vmClusterBindingInstance = &VMClusterBindingProviderImpl{
			dbAccess: bindings, clusterDbAccess: clusters, addonDbAccess: addons,
		}
	})
	return vmClusterBindingInstance
}

// CreateBinding 校验两端类型、拓扑并创建绑定。
func (v *VMClusterBindingProviderImpl) CreateBinding(
	ctx *commentity.DbsContext, entity *metaentity.VMClusterBindingEntity,
) (*metaentity.VMClusterBindingEntity, error) {
	if entity == nil {
		return nil, errors.New("VM cluster binding is required")
	}
	if err := metaentity.ValidateVMClusterBindingPair(entity.SelectClusterID, entity.StorageClusterID); err != nil {
		return nil, err
	}
	if ctx == nil || ctx.BkAdditional == nil || strings.TrimSpace(ctx.BkAdditional.BkUserName) == "" {
		return nil, errors.New("bk_username is required")
	}
	username := ctx.BkAdditional.BkUserName
	if utf8.RuneCountInString(username) > 50 {
		return nil, errors.New("bk_username must not exceed 50 characters")
	}
	if err := v.validateClusters(entity.SelectClusterID, entity.StorageClusterID); err != nil {
		return nil, err
	}
	created, err := v.dbAccess.Create(&metamodel.VMClusterBindingModel{
		SelectClusterID: entity.SelectClusterID, StorageClusterID: entity.StorageClusterID,
		CreatedBy: username, UpdatedBy: username,
	})
	if err != nil {
		return nil, errors.Wrap(err, "failed to create VM cluster binding")
	}
	var result metaentity.VMClusterBindingEntity
	if err := copier.Copy(&result, created); err != nil {
		return nil, errors.Wrap(err, "failed to copy VM cluster binding")
	}
	return &result, nil
}

func (v *VMClusterBindingProviderImpl) validateClusters(selectID, storageID uint64) error {
	addons := make(map[uint64]*metamodel.K8sCrdStorageAddonModel)
	for _, endpoint := range []struct {
		id       uint64
		topology string
	}{{selectID, "select"}, {storageID, "cluster"}} {
		cluster, err := v.clusterDbAccess.FindByID(endpoint.id)
		if errors.Is(err, gorm.ErrRecordNotFound) || (err == nil && cluster == nil) {
			return errors.Errorf("cluster %d does not exist", endpoint.id)
		}
		if err != nil {
			return errors.Wrapf(err, "failed to find cluster %d", endpoint.id)
		}
		if cluster.TopoName != endpoint.topology {
			return errors.Errorf("cluster %d must use topology %s", endpoint.id, endpoint.topology)
		}
		addon, ok := addons[cluster.AddonID]
		if !ok {
			addon, err = v.addonDbAccess.FindByID(cluster.AddonID)
			if errors.Is(err, gorm.ErrRecordNotFound) || (err == nil && addon == nil) {
				return errors.Errorf("addon %d for cluster %d does not exist", cluster.AddonID, endpoint.id)
			}
			if err != nil {
				return errors.Wrapf(err, "failed to find addon %d for cluster %d", cluster.AddonID, endpoint.id)
			}
			addons[cluster.AddonID] = addon
		}
		if addon.AddonType != "victoriametrics" {
			return errors.Errorf("cluster %d must belong to VictoriaMetrics", endpoint.id)
		}
	}
	return nil
}

// Unbind 删除指定关系，不依赖两端集群是否仍存在。
func (v *VMClusterBindingProviderImpl) Unbind(selectID, storageID uint64) (uint64, error) {
	if err := metaentity.ValidateVMClusterBindingPair(selectID, storageID); err != nil {
		return 0, err
	}
	return v.dbAccess.DeleteByClusterIDs(selectID, storageID)
}

// DeleteBySelectClusterID 在查询集群下架时清理其全部绑定，无绑定时返回零行。
func (v *VMClusterBindingProviderImpl) DeleteBySelectClusterID(selectID uint64) (uint64, error) {
	if err := metaentity.ValidateVMClusterBindingID("selectClusterId", selectID); err != nil {
		return 0, err
	}
	return v.dbAccess.DeleteBySelectClusterID(selectID)
}

// ListBindings 分页返回关系及审计信息，不加载关联集群详情。
func (v *VMClusterBindingProviderImpl) ListBindings(
	params *metaentity.VMClusterBindingQueryParams, pagination *commentity.Pagination,
) ([]*metaentity.VMClusterBindingEntity, uint64, error) {
	if pagination == nil {
		return nil, 0, errors.New("pagination is required")
	}
	if err := params.Validate(pagination.Page, pagination.Limit); err != nil {
		return nil, 0, err
	}
	models, count, err := v.dbAccess.ListByPage(params, pagination)
	if err != nil {
		return nil, 0, errors.Wrap(err, "failed to list VM cluster bindings")
	}
	entities := make([]*metaentity.VMClusterBindingEntity, 0, len(models))
	if err := copier.Copy(&entities, models); err != nil {
		return nil, 0, errors.Wrap(err, "failed to copy VM cluster bindings")
	}
	return entities, count, nil
}
