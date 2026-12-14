package entity

import (
	"fmt"
	commconst "k8s-dbs/common/constant"
	commtypes "k8s-dbs/common/types"
	"math"
)

// VMClusterBindingEntity VM 集群绑定关系。
type VMClusterBindingEntity struct {
	ID               uint64                 `json:"id"`
	SelectClusterID  uint64                 `json:"selectClusterId"`
	StorageClusterID uint64                 `json:"storageClusterId"`
	CreatedBy        string                 `json:"createdBy"`
	CreatedAt        commtypes.JSONDatetime `json:"createdAt"`
	UpdatedBy        string                 `json:"updatedBy"`
	UpdatedAt        commtypes.JSONDatetime `json:"updatedAt"`
}

// ValidateVMClusterBindingID 校验本地集群元数据的有符号 BIGINT 标识。
func ValidateVMClusterBindingID(name string, id uint64) error {
	if id == 0 || id > math.MaxInt64 {
		return fmt.Errorf("%s must be between 1 and %d", name, int64(math.MaxInt64))
	}
	return nil
}

// ValidateVMClusterBindingPair 防止不完整或自关联的双端条件。
func ValidateVMClusterBindingPair(selectID, storageID uint64) error {
	if err := ValidateVMClusterBindingID("selectClusterId", selectID); err != nil {
		return err
	}
	if err := ValidateVMClusterBindingID("storageClusterId", storageID); err != nil {
		return err
	}
	if selectID == storageID {
		return fmt.Errorf("selectClusterId and storageClusterId must differ")
	}
	return nil
}

// Validate 校验筛选及分页，避免空条件检索和 offset 溢出。
func (p *VMClusterBindingQueryParams) Validate(page, limit int) error {
	if p == nil || (p.SelectClusterID == nil && p.StorageClusterID == nil) {
		return fmt.Errorf("selectClusterId or storageClusterId is required")
	}
	if p.SelectClusterID != nil {
		if err := ValidateVMClusterBindingID("selectClusterId", *p.SelectClusterID); err != nil {
			return err
		}
	}
	if p.StorageClusterID != nil {
		if err := ValidateVMClusterBindingID("storageClusterId", *p.StorageClusterID); err != nil {
			return err
		}
	}
	if page < 1 || limit < 1 || limit > commconst.MaxFetchSize {
		return fmt.Errorf("page must be positive and limit must be between 1 and %d", commconst.MaxFetchSize)
	}
	if page-1 > math.MaxInt/limit {
		return fmt.Errorf("pagination offset exceeds supported range")
	}
	return nil
}
