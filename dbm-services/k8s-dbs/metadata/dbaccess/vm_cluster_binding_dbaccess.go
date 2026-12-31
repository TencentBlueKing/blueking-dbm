package dbaccess

import (
	commentity "k8s-dbs/common/entity"
	metaentity "k8s-dbs/metadata/entity"
	metamodel "k8s-dbs/metadata/model"
	"sync"

	"github.com/go-sql-driver/mysql"
	"github.com/pkg/errors"
	"gorm.io/gorm"
)

// ErrVMClusterBindingExists 表示该双端关系已经存在。
var ErrVMClusterBindingExists = errors.New("VM cluster binding already exists")

// VMClusterBindingDbAccess 绑定关系数据库访问接口。
type VMClusterBindingDbAccess interface {
	Create(model *metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error)
	DeleteByClusterIDs(selectID, storageID uint64) (uint64, error)
	DeleteBySelectClusterID(selectID uint64) (uint64, error)
	ListByPage(params *metaentity.VMClusterBindingQueryParams, pagination *commentity.Pagination) (
		[]*metamodel.VMClusterBindingModel, uint64, error)
}

// VMClusterBindingDbAccessImpl 绑定关系数据库访问实现。
type VMClusterBindingDbAccessImpl struct {
	db *gorm.DB
}

var (
	vmClusterBindingInstance VMClusterBindingDbAccess
	vmClusterBindingOnce     sync.Once
)

// GetVMClusterBindingDbAccess 获取绑定关系数据访问单例。
func GetVMClusterBindingDbAccess(db *gorm.DB) VMClusterBindingDbAccess {
	vmClusterBindingOnce.Do(func() {
		vmClusterBindingInstance = &VMClusterBindingDbAccessImpl{db: db}
	})
	return vmClusterBindingInstance
}

// Create 在同一事务内创建并回读数据库生成的审计时间。
func (v *VMClusterBindingDbAccessImpl) Create(model *metamodel.VMClusterBindingModel) (
	*metamodel.VMClusterBindingModel, error,
) {
	if model == nil {
		return nil, errors.New("VM cluster binding is required")
	}
	if err := metaentity.ValidateVMClusterBindingPair(model.SelectClusterID, model.StorageClusterID); err != nil {
		return nil, err
	}
	created := metamodel.VMClusterBindingModel{
		SelectClusterID: model.SelectClusterID, StorageClusterID: model.StorageClusterID,
		CreatedBy: model.CreatedBy, UpdatedBy: model.UpdatedBy,
	}
	err := v.db.Transaction(func(tx *gorm.DB) error {
		if err := tx.Create(&created).Error; err != nil {
			return err
		}
		return tx.First(&created, created.ID).Error
	})
	if err != nil {
		var mysqlErr *mysql.MySQLError
		if errors.As(err, &mysqlErr) && mysqlErr.Number == 1062 {
			return nil, ErrVMClusterBindingExists
		}
		return nil, errors.Wrapf(err, "failed to create VM binding %d -> %d", model.SelectClusterID, model.StorageClusterID)
	}
	return &created, nil
}

// DeleteByClusterIDs 仅物理删除指定双端关系，不验证集群是否仍然存在。
func (v *VMClusterBindingDbAccessImpl) DeleteByClusterIDs(selectID, storageID uint64) (uint64, error) {
	if err := metaentity.ValidateVMClusterBindingPair(selectID, storageID); err != nil {
		return 0, err
	}
	result := v.db.Where("select_cluster_id = ? AND storage_cluster_id = ?", selectID, storageID).
		Delete(&metamodel.VMClusterBindingModel{})
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to delete VM binding %d -> %d", selectID, storageID)
	}
	return uint64(result.RowsAffected), nil
}

// DeleteBySelectClusterID 删除指定查询集群的全部绑定，不匹配存储端 ID。
func (v *VMClusterBindingDbAccessImpl) DeleteBySelectClusterID(selectID uint64) (uint64, error) {
	if err := metaentity.ValidateVMClusterBindingID("selectClusterId", selectID); err != nil {
		return 0, err
	}
	result := v.db.Where("select_cluster_id = ?", selectID).Delete(&metamodel.VMClusterBindingModel{})
	if result.Error != nil {
		return 0, errors.Wrapf(result.Error, "failed to delete VM bindings for select cluster %d", selectID)
	}
	return uint64(result.RowsAffected), nil
}

// ListByPage 按任一端或双端检索，并使用相同条件统计总数。
func (v *VMClusterBindingDbAccessImpl) ListByPage(
	params *metaentity.VMClusterBindingQueryParams, pagination *commentity.Pagination,
) ([]*metamodel.VMClusterBindingModel, uint64, error) {
	if pagination == nil {
		return nil, 0, errors.New("pagination is required")
	}
	if err := params.Validate(pagination.Page, pagination.Limit); err != nil {
		return nil, 0, err
	}
	query := v.db.Model(&metamodel.VMClusterBindingModel{})
	order := "select_cluster_id ASC"
	if params.SelectClusterID != nil {
		query = query.Where("select_cluster_id = ?", *params.SelectClusterID)
		order = "storage_cluster_id ASC"
	}
	if params.StorageClusterID != nil {
		query = query.Where("storage_cluster_id = ?", *params.StorageClusterID)
	}
	var count int64
	if err := query.Count(&count).Error; err != nil {
		return nil, 0, errors.Wrap(err, "failed to count VM cluster bindings")
	}
	models := make([]*metamodel.VMClusterBindingModel, 0)
	err := query.Order(order).Offset((pagination.Page - 1) * pagination.Limit).Limit(pagination.Limit).Find(&models).Error
	if err != nil {
		return nil, 0, errors.Wrap(err, "failed to list VM cluster bindings")
	}
	return models, uint64(count), nil
}
