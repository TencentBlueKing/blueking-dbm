package controller

import (
	"k8s-dbs/common/api"
	commconst "k8s-dbs/common/constant"
	commentity "k8s-dbs/common/entity"
	"k8s-dbs/errors"
	metaentity "k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/provider"
	metareq "k8s-dbs/metadata/vo/request"
	metaresp "k8s-dbs/metadata/vo/response"

	"github.com/gin-gonic/gin"
	"github.com/jinzhu/copier"
)

// VMClusterBindingController 维护与检索 VM 集群绑定元数据。
type VMClusterBindingController struct {
	bindingProvider provider.VMClusterBindingProvider
}

// NewVMClusterBindingController 构造绑定关系控制器。
func NewVMClusterBindingController(p provider.VMClusterBindingProvider) *VMClusterBindingController {
	return &VMClusterBindingController{bindingProvider: p}
}

// CreateBinding 创建 VM 集群绑定。
func (c *VMClusterBindingController) CreateBinding(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaVMClusterBindingCreate)
	var req metareq.VMClusterBindingRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	if err := req.Validate(); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	entity := &metaentity.VMClusterBindingEntity{
		SelectClusterID: req.SelectClusterID, StorageClusterID: req.StorageClusterID,
	}
	dbsCtx := &commentity.DbsContext{BkAdditional: &req.BKAdditional}
	created, err := c.bindingProvider.CreateBinding(dbsCtx, entity)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.CreateMetaDataError, err))
		return
	}
	var data metaresp.VMClusterBindingResponse
	if err := copier.Copy(&data, created); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.CreateMetaDataError, err))
		return
	}
	api.SuccessResponse(ctx, data, commconst.Success)
}

// Unbind 从具名 JSON 字段读取双端标识，精确解绑。
func (c *VMClusterBindingController) Unbind(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaVMClusterBindingDelete)
	var req metareq.VMClusterUnbindRequest
	if err := ctx.ShouldBindJSON(&req); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	if err := req.Validate(); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	rows, err := c.bindingProvider.Unbind(req.SelectClusterID, req.StorageClusterID)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.DeleteMetaDataError, err))
		return
	}
	api.SuccessResponse(ctx, map[string]uint64{"rows": rows}, commconst.Success)
}

// ListBindings 按双端条件分页查询绑定关系。
func (c *VMClusterBindingController) ListBindings(ctx *gin.Context) {
	ctx.Set(commconst.APIName, commconst.APIMetaVMClusterBindingList)
	params, pagination, err := metareq.ParseVMClusterBindingQuery(ctx.Request.URL.Query())
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.ParameterInvalidError, err))
		return
	}
	entities, count, err := c.bindingProvider.ListBindings(params, pagination)
	if err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	data := make([]metaresp.VMClusterBindingResponse, 0, len(entities))
	if err := copier.Copy(&data, entities); err != nil {
		api.ErrorResponse(ctx, errors.NewK8sDbsError(errors.GetMetaDataError, err))
		return
	}
	api.SuccessResponse(ctx, metaresp.PageResult{Count: count, Result: data}, commconst.Success)
}
