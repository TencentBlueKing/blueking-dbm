package request

import (
	"fmt"
	commconst "k8s-dbs/common/constant"
	commentity "k8s-dbs/common/entity"
	metaentity "k8s-dbs/metadata/entity"
	"net/url"
	"strconv"
	"strings"
	"unicode/utf8"
)

// VMClusterBindingRequest 创建绑定，仅允许客户端提供双端标识和操作用户。
type VMClusterBindingRequest struct {
	SelectClusterID         uint64 `json:"selectClusterId" binding:"required"`
	StorageClusterID        uint64 `json:"storageClusterId" binding:"required"`
	commentity.BKAdditional `json:",inline"`
}

// Validate 校验集群标识与审计用户。
func (r *VMClusterBindingRequest) Validate() error {
	if err := metaentity.ValidateVMClusterBindingPair(r.SelectClusterID, r.StorageClusterID); err != nil {
		return err
	}
	if strings.TrimSpace(r.BkUserName) == "" || utf8.RuneCountInString(r.BkUserName) > 50 {
		return fmt.Errorf("bk_username must contain 1 to 50 characters and must not be blank")
	}
	return nil
}

// VMClusterUnbindRequest 解绑必须通过 JSON 明确指定两端，不能按单端批量删除。
type VMClusterUnbindRequest struct {
	SelectClusterID  uint64 `json:"selectClusterId" binding:"required"`
	StorageClusterID uint64 `json:"storageClusterId" binding:"required"`
}

// Validate 校验解绑双端标识。
func (r *VMClusterUnbindRequest) Validate() error {
	return metaentity.ValidateVMClusterBindingPair(r.SelectClusterID, r.StorageClusterID)
}

// ParseVMClusterBindingQuery 解析可选双端条件与分页，不写入 HTTP 响应。
func ParseVMClusterBindingQuery(values url.Values) (
	*metaentity.VMClusterBindingQueryParams, *commentity.Pagination, error,
) {
	selectID, err := parseVMClusterID(values, "selectClusterId")
	if err != nil {
		return nil, nil, err
	}
	storageID, err := parseVMClusterID(values, "storageClusterId")
	if err != nil {
		return nil, nil, err
	}
	page, err := parseVMPositiveInt(values, commconst.ParamsPage, commconst.DefaultPage)
	if err != nil {
		return nil, nil, err
	}
	limit, err := parseVMPositiveInt(values, commconst.ParamsLimit, commconst.DefaultPageLimit)
	if err != nil {
		return nil, nil, err
	}
	if limit > commconst.MaxFetchSize {
		limit = commconst.MaxFetchSize
	}
	params := &metaentity.VMClusterBindingQueryParams{SelectClusterID: selectID, StorageClusterID: storageID}
	pagination := &commentity.Pagination{Page: page, Limit: limit}
	if err := params.Validate(page, limit); err != nil {
		return nil, nil, err
	}
	return params, pagination, nil
}

func parseVMClusterID(values url.Values, name string) (*uint64, error) {
	items, present := values[name]
	if !present {
		return nil, nil
	}
	if len(items) != 1 {
		return nil, fmt.Errorf("%s must be specified once", name)
	}
	id, err := strconv.ParseUint(items[0], 10, 63)
	if err != nil {
		return nil, fmt.Errorf("%s must be a positive signed BIGINT", name)
	}
	if err := metaentity.ValidateVMClusterBindingID(name, id); err != nil {
		return nil, err
	}
	return &id, nil
}

func parseVMPositiveInt(values url.Values, name string, fallback int) (int, error) {
	items, present := values[name]
	if !present {
		return fallback, nil
	}
	if len(items) != 1 {
		return 0, fmt.Errorf("%s must be specified once", name)
	}
	value, err := strconv.Atoi(items[0])
	if err != nil || value < 1 {
		return 0, fmt.Errorf("%s must be a positive integer", name)
	}
	return value, nil
}
