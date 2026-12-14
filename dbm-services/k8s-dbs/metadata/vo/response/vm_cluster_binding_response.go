package response

import commtypes "k8s-dbs/common/types"

// VMClusterBindingResponse 当前 VM 绑定记录及审计字段。
type VMClusterBindingResponse struct {
	ID               uint64                 `json:"id"`
	SelectClusterID  uint64                 `json:"selectClusterId"`
	StorageClusterID uint64                 `json:"storageClusterId"`
	CreatedBy        string                 `json:"createdBy"`
	CreatedAt        commtypes.JSONDatetime `json:"createdAt"`
	UpdatedBy        string                 `json:"updatedBy"`
	UpdatedAt        commtypes.JSONDatetime `json:"updatedAt"`
}
