package model

import (
	commtypes "k8s-dbs/common/types"
	"k8s-dbs/metadata/constant"
)

// VMClusterBindingModel VM 查询拓扑与完整集群拓扑的当前绑定。
type VMClusterBindingModel struct {
	ID               uint64                 `gorm:"type:bigint;primaryKey;autoIncrement;column:id" json:"id"`
	SelectClusterID  uint64                 `gorm:"type:bigint;not null;column:select_cluster_id;uniqueIndex:uk_select_storage,priority:1;index:idx_storage_select,priority:2" json:"selectClusterId"`   //nolint:lll
	StorageClusterID uint64                 `gorm:"type:bigint;not null;column:storage_cluster_id;uniqueIndex:uk_select_storage,priority:2;index:idx_storage_select,priority:1" json:"storageClusterId"` //nolint:lll
	CreatedBy        string                 `gorm:"size:50;not null;column:created_by" json:"createdBy"`
	CreatedAt        commtypes.JSONDatetime `gorm:"type:timestamp;not null;default:CURRENT_TIMESTAMP;column:created_at" json:"createdAt"` //nolint:lll
	UpdatedBy        string                 `gorm:"size:50;not null;column:updated_by" json:"updatedBy"`
	UpdatedAt        commtypes.JSONDatetime `gorm:"type:timestamp;not null;default:CURRENT_TIMESTAMP on update CURRENT_TIMESTAMP;column:updated_at" json:"updatedAt"` //nolint:lll
}

// TableName 返回绑定关系表名。
func (VMClusterBindingModel) TableName() string {
	return constant.TbVMClusterBinding
}
