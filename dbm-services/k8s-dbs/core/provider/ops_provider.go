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
	"encoding/json"
	"fmt"
	commentity "k8s-dbs/common/entity"
	commutil "k8s-dbs/common/util"
	infrautil "k8s-dbs/infrastructure/util"
	"runtime"
	"strings"

	coreconst "k8s-dbs/core/constant"
	coreentity "k8s-dbs/core/entity"
	coreutil "k8s-dbs/core/util"
	dbserrors "k8s-dbs/errors"
	"k8s-dbs/infrastructure/thirdapi"

	metaentity "k8s-dbs/metadata/entity"
	metaprovider "k8s-dbs/metadata/provider"
	metautil "k8s-dbs/metadata/util"
	"log/slog"

	"reflect"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"

	"github.com/pkg/errors"

	kbtypes "github.com/apecloud/kbcli/pkg/types"
	opv1 "github.com/apecloud/kubeblocks/apis/operations/v1alpha1"

	corev1 "k8s.io/api/core/v1"

	addonopschecker "k8s-dbs/core/checker/addonoperation"
)

// 操作类型到同步方法的映射
var operationSyncMap = map[string]func(*metaentity.K8sCrdClusterEntity, *thirdapi.DbmAPIService){
	"doExposeCluster":     infrautil.AsyncClusterExposed,
	"doStopCluster":       infrautil.AsyncClusterStopped,
	"doStartCluster":      infrautil.AsyncClusterStarted,
	"doRestartCluster":    infrautil.AsyncClusterRestarted,
	"doHorizontalScaling": infrautil.AsyncClusterHScaled,
	"doVerticalScaling":   infrautil.AsyncClusterVScaled,
	"doVolumeExpansion":   infrautil.AsyncClusterVolumeExpanded,
}

// OpsRequestProvider the OpsRequest provider struct
type OpsRequestProvider struct {
	opsRequestProvider    metaprovider.K8sCrdOpsRequestProvider
	clusterMetaProvider   metaprovider.K8sCrdClusterProvider
	clusterProvider       *ClusterProvider
	clusterConfigProvider metaprovider.K8sClusterConfigProvider
	reqRecordProvider     metaprovider.ClusterRequestRecordProvider
	releaseMetaProvider   metaprovider.AddonClusterReleaseProvider
	dbmAPIService         *thirdapi.DbmAPIService
}

// OpsRequestProviderOption OpsRequestProvider 的函数选项
type OpsRequestProviderOption func(*OpsRequestProvider)

// OpsRequestProviderBuilder 辅助构建 OpsRequestProvider
type OpsRequestProviderBuilder struct{}

// NewOpsReqProvider 创建 OpsReqProvider 实例
func NewOpsReqProvider(opts ...OpsRequestProviderOption) (*OpsRequestProvider, error) {
	provider := &OpsRequestProvider{}
	for _, opt := range opts {
		opt(provider)
	}
	if err := provider.validateProvider(); err != nil {
		slog.Error("failed to validate ops request provider", "error", err)
		return nil, err
	}
	return provider, nil
}

// WithOpsRequestMeta 设置 opsRequestProvider
func (o *OpsRequestProviderBuilder) WithOpsRequestMeta(
	provider metaprovider.K8sCrdOpsRequestProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.opsRequestProvider = provider
	}
}

// WithClusterMeta 设置 ClusterMetaProvider
func (o *OpsRequestProviderBuilder) WithClusterMeta(
	provider metaprovider.K8sCrdClusterProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.clusterMetaProvider = provider
	}
}

// WithClusterConfigMeta 设置 ClusterConfigMetaProvider
func (o *OpsRequestProviderBuilder) WithClusterConfigMeta(
	provider metaprovider.K8sClusterConfigProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.clusterConfigProvider = provider
	}
}

// WithReqRecordMeta 设置 reqRecordProvider
func (o *OpsRequestProviderBuilder) WithReqRecordMeta(
	provider metaprovider.ClusterRequestRecordProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.reqRecordProvider = provider
	}
}

// WithReleaseMeta 设置 ReleaseMetaProvider
func (o *OpsRequestProviderBuilder) WithReleaseMeta(
	provider metaprovider.AddonClusterReleaseProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.releaseMetaProvider = provider
	}
}

// WithClusterProvider 设置 ClusterProvider
func (o *OpsRequestProviderBuilder) WithClusterProvider(
	provider *ClusterProvider,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.clusterProvider = provider
	}
}

// WithDbmAPIService 设置 DbmAPIService
func (o *OpsRequestProviderBuilder) WithDbmAPIService(
	service *thirdapi.DbmAPIService,
) OpsRequestProviderOption {
	return func(p *OpsRequestProvider) {
		p.dbmAPIService = service
	}
}

// ClusterOperationFn 集群运维操作函数定义
type ClusterOperationFn func(*commentity.DbsContext, *coreentity.Request) (*coreentity.Metadata, error)

// ReleaseMetaUpdateFn 集群 Release 元数据更新函数定义
type ReleaseMetaUpdateFn func(
	clusterConfigMetaProvider metaprovider.K8sClusterConfigProvider,
	releaseMetaProvider metaprovider.AddonClusterReleaseProvider,
	request *coreentity.Request,
	k8sClusterConfigID uint64) (*metaentity.AddonClusterReleaseEntity, error)

// withMetaDataSync 同步元数据信息变更
func (o *OpsRequestProvider) withMetaDataSync(
	dbsCtx *commentity.DbsContext,
	request *coreentity.Request,
	clusterOpsFn ClusterOperationFn,
	releaseUpdateFn ReleaseMetaUpdateFn,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		wrappedErr := errors.Wrapf(err, "k8s %s 集群查找失败", request.K8sClusterName)
		slog.Error("k8s 集群查询失败", "error", wrappedErr)
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	dbsCtx.K8sClusterConfigID = k8sClusterConfig.ID
	dbsCtx.K8sClusterConfig = k8sClusterConfig
	_, err = metautil.GetClusterMeta(o.clusterMetaProvider, request, dbsCtx.K8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	// 记录审计日志
	addedRequestEntity, err := metautil.SaveAuditLog(o.reqRecordProvider, request, dbsCtx.RequestType)
	if err != nil {
		return nil, err
	}
	dbsCtx.RequestID = addedRequestEntity.RequestID

	// 执行集群运维操作
	result, err := clusterOpsFn(dbsCtx, request)
	if err != nil {
		return nil, err
	}

	if releaseUpdateFn != nil {
		// 更新 cluster release 元数据
		_, err = releaseUpdateFn(o.clusterConfigProvider, o.releaseMetaProvider, request, dbsCtx.K8sClusterConfigID)
		if err != nil {
			return nil, err
		}
	}

	// 更新 cluster 元数据
	updatedClusterEntity, err := metautil.UpdateClusterMeta(o.clusterMetaProvider, dbsCtx, request)
	if err != nil {
		return nil, err
	}

	// 异步同步逻辑
	o.asyncSyncToDBM(dbsCtx, clusterOpsFn, updatedClusterEntity)
	return result, nil
}

// asyncSyncToDBM 异步同步到DBM系统
func (o *OpsRequestProvider) asyncSyncToDBM(
	dbsCtx *commentity.DbsContext,
	clusterOpsFn ClusterOperationFn,
	updatedClusterEntity *metaentity.K8sCrdClusterEntity,
) {
	if !dbsCtx.BkAdditional.ShouldAsyncToDBM() {
		return
	}

	// 获取操作类型名称
	operationType := o.getOperationType(clusterOpsFn)
	if operationType == "" {
		return
	}

	// 根据操作类型调用对应的同步方法
	if syncFunc, exists := operationSyncMap[operationType]; exists {
		syncFunc(updatedClusterEntity, o.dbmAPIService)
	}
}

// getOperationType 获取操作类型名称
func (o *OpsRequestProvider) getOperationType(clusterOpsFn ClusterOperationFn) string {
	funcValue := reflect.ValueOf(clusterOpsFn)
	if funcValue.IsNil() || funcValue.Kind() != reflect.Func {
		return ""
	}

	funcPC := funcValue.Pointer()
	if funcPC == 0 {
		return ""
	}

	funcInfo := runtime.FuncForPC(funcPC)
	if funcInfo == nil {
		return ""
	}

	funcName := funcInfo.Name()
	// 从函数名中提取操作类型，如 "doExposeCluster"
	for opType := range operationSyncMap {
		if strings.Contains(funcName, opType) {
			return opType
		}
	}
	return ""
}

// GetOpsRequestStatus get opsRequest status
func (o *OpsRequestProvider) GetOpsRequestStatus(request *coreentity.Request) (*coreentity.OpsRequestStatus, error) {
	responseData, err := o.DescribeOpsRequest(request)
	if err != nil {
		return nil, err
	}
	return responseData.OpsRequestStatus, nil
}

// CancelOpsRequest cancel opsRequest
func (o *OpsRequestProvider) CancelOpsRequest(request *coreentity.Request) error {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return errors.Wrapf(err, "failed to get k8sClusterConfig: %s", request.K8sClusterName)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return errors.Wrapf(err, "failed to create k8sClient: %s", request.K8sClusterName)
	}

	crd := &coreentity.CustomResourceDefinition{
		ResourceName:         request.ClusterName,
		Namespace:            request.Namespace,
		GroupVersionResource: kbtypes.ClusterGVR(),
	}
	/**
	有些opsRequest一直卡在running状态，直接删除opsRequest可能会卡住，因为svc的资源是pending状态
	所以需要先清理掉pending的svc，然后再删除opsRequest
	*/
	cleanServiceName := request.ComponentName + "-" + request.Service.Name
	err = o.doCleanService(request, cleanServiceName)
	if err != nil {
		return errors.Wrapf(err, "failed to clean service: %v", err)
	}
	// 执行删除opsRequest
	return o.doCancelOpsRequest(request, crd, k8sClient)
}

// doCleanSvc 清理 service
func (o *OpsRequestProvider) doCleanService(request *coreentity.Request, cleanServiceName string) error {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return errors.Wrapf(err, "failed to get k8sClusterConfig: %s", request.K8sClusterName)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return errors.Wrapf(err, "failed to create k8sClient: %s", request.K8sClusterName)
	}
	crd := &coreentity.CustomResourceDefinition{
		ResourceName:         request.ClusterName,
		Namespace:            request.Namespace,
		GroupVersionResource: kbtypes.ClusterGVR(),
	}
	// 要清理的service名称
	serviceName := cleanServiceName
	// 获取cluster配置
	clusterConfig, err := coreutil.GetCRD(k8sClient, crd)
	if err != nil {
		return err
	}

	clusterObject := clusterConfig.UnstructuredContent()
	spec, found := clusterObject["spec"].(map[string]interface{})
	// spec不存在时返回，证明没有需要清理的
	if !found {
		return nil
	}
	// 获取 services 列表
	// service不存在时返回，证明没有需要清理的
	services, found := spec["services"].([]interface{})
	if !found {
		return nil
	}

	// 过滤掉要删除的 service
	var filteredServices []interface{}
	for _, service := range services {
		serviceMap := service.(map[string]interface{})
		if serviceMap["serviceName"] != serviceName {
			filteredServices = append(filteredServices, service)
		}
	}

	// 不相等时，证明需要清理
	if len(filteredServices) != len(services) {
		// 将修改后的内容设置回 clusterConfig
		if err := unstructured.SetNestedSlice(clusterConfig.Object, filteredServices, "spec", "services"); err != nil {
			return errors.Wrapf(err, "failed to update services column: %v", err)
		}

		// 更新cluster
		_, err := coreutil.UpdateCRD(k8sClient, crd, clusterConfig)
		if err != nil {
			return errors.Wrapf(err, "failed update clusterConfig: %v", err)
		}
	}
	return nil
}

// doCancelOpsRequest cancel opsRequest
func (o *OpsRequestProvider) doCancelOpsRequest(
	request *coreentity.Request,
	crd *coreentity.CustomResourceDefinition,
	k8sClient *commutil.K8sClient,
) error {
	crd.ResourceName = request.OpsRequestName
	crd.GroupVersionResource = kbtypes.OpsGVR()
	err := coreutil.DeleteCRD(k8sClient, crd)
	if err != nil {
		return errors.Wrapf(err, "failed delete opsRequest: %v", err)
	}
	return nil
}

// VerticalScaling Create a verticalScaling of opsRequest
func (o *OpsRequestProvider) VerticalScaling(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doVerticalScaling, metautil.UpdateValWithCompList)
}

// doVerticalScaling 垂直扩容具体实现
func (o *OpsRequestProvider) doVerticalScaling(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	verticalScaling, err := coreutil.CreateVerticalScalingObject(request)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		verticalScaling,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, verticalScaling); err != nil {
		return nil, errors.Wrapf(err, "下发垂直扩容任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(verticalScaling.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取垂直扩容任务详情失败")
	}
	return &responseData.Metadata, nil
}

// HorizontalScaling 水平扩容装饰方法
func (o *OpsRequestProvider) HorizontalScaling(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	clusterEntity, err := o.checkClusterExists(ctx, request)
	if err != nil {
		return nil, err
	}
	for _, component := range request.HorizontalScalingList {
		checkResult, err := addonopschecker.ComponentOpsChecker.Check(
			ctx,
			addonopschecker.AddonType(clusterEntity.AddonInfo.AddonType),
			addonopschecker.AddonComponent(component.ComponentName),
			addonopschecker.OperationType(ctx.RequestType),
			request,
		)
		if err != nil || !checkResult {
			return nil, err
		}
	}

	return o.withMetaDataSync(ctx, request, o.doHorizontalScaling, metautil.UpdateValWithHScaling)
}

// checkClusterExists 检查集群是否存在
func (o *OpsRequestProvider) checkClusterExists(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*metaentity.K8sCrdClusterEntity, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError,
			errors.Wrapf(err, "未找到对应的 k8s 集群信息,集群名称:%s, 错误详情", request.K8sClusterName))
	}
	ctx.K8sClusterConfig = k8sClusterConfig
	clusterEntity, err := o.clusterMetaProvider.FindByParams(&metaentity.ClusterQueryParams{
		K8sClusterConfigID: k8sClusterConfig.ID,
		ClusterName:        request.ClusterName,
		Namespace:          request.Namespace,
	})
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError,
			errors.Wrapf(err, "集群 %s 元数据查找失败，请稍后请重试", request.ClusterName))
	}
	if clusterEntity == nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError,
			errors.Wrapf(err, "集群 %s 不存在，请确认集群是否已部署", request.ClusterName))
	}
	return clusterEntity, nil
}

// doHorizontalScaling 水平扩容具体实现
func (o *OpsRequestProvider) doHorizontalScaling(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	horizontalScaling, err := coreutil.CreateHorizontalScalingObject(request)
	if err != nil {
		return nil, err
	}

	// save opsRequest metadata
	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		horizontalScaling,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, horizontalScaling); err != nil {
		return nil, errors.Wrapf(err, "下发水平扩容任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(horizontalScaling.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取水平扩容任务详情失败")
	}
	return &responseData.Metadata, nil
}

// VolumeExpansion 磁盘扩容装饰方法
func (o *OpsRequestProvider) VolumeExpansion(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	clusterEntity, err := o.checkClusterExists(ctx, request)
	if err != nil {
		return nil, err
	}
	for _, component := range request.ComponentList {
		checkResult, err := addonopschecker.ComponentOpsChecker.Check(
			ctx,
			addonopschecker.AddonType(clusterEntity.AddonInfo.AddonType),
			addonopschecker.AddonComponent(component.ComponentName),
			addonopschecker.OperationType(ctx.RequestType),
			request,
		)
		if err != nil || !checkResult {
			return nil, err
		}
	}

	return o.withMetaDataSync(ctx, request, o.doVolumeExpansion, metautil.UpdateValWithVolumeExpansion)
}

// doVolumeExpansion 磁盘扩容具体实现
func (o *OpsRequestProvider) doVolumeExpansion(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	clusterInfo, err := coreutil.GetClusterInfo(request, k8sClient)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetClusterError, err)
	}

	volumeExpansion, err := coreutil.CreateVolumeExpansionObject(request, clusterInfo)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		volumeExpansion,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, volumeExpansion); err != nil {
		return nil, errors.Wrapf(err, "下发磁盘扩容任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(volumeExpansion.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取磁盘扩容任务详情失败")
	}
	return &responseData.Metadata, nil
}

// StartCluster 启动集群装饰方法
func (o *OpsRequestProvider) StartCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doStartCluster, nil)
}

// doStartCluster 启动集群
func (o *OpsRequestProvider) doStartCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	start, err := coreutil.CreateStartClusterObject(request)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		start,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, start); err != nil {
		return nil, errors.Wrapf(err, "下发集群启动任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(start.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取集群启动任务详情失败")
	}

	return &responseData.Metadata, nil
}

// RestartCluster 重启集群装饰方法
func (o *OpsRequestProvider) RestartCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doRestartCluster, nil)
}

// RestartCluster 重启集群装饰方法
func (o *OpsRequestProvider) doRestartCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	if request.RestartList == nil {
		clusterResponseData, err := o.clusterProvider.DescribeCluster(request)
		if err != nil {
			return nil, dbserrors.NewK8sDbsError(dbserrors.DescribeClusterError, err)
		}
		request.RestartList = make([]opv1.ComponentOps, 0, len(clusterResponseData.Spec.ComponentList))
		for _, comp := range clusterResponseData.Spec.ComponentList {
			request.RestartList = append(request.RestartList, opv1.ComponentOps{ComponentName: comp.ComponentName})
		}
	}
	restart, err := coreutil.CreateRestartClusterObject(request)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		restart,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, restart); err != nil {
		return nil, errors.Wrapf(err, "下发集群重启任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(restart.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取集群重启任务详情失败")
	}
	return &responseData.Metadata, nil
}

// StopCluster 停止集群
func (o *OpsRequestProvider) StopCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doStopCluster, nil)
}

// doStopCluster 停止集群
func (o *OpsRequestProvider) doStopCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	stop, err := coreutil.CreateStopClusterObject(request)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		stop,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	err = coreutil.CreateCRD(k8sClient, stop)
	if err != nil {
		return nil, errors.Wrapf(err, "下发集群停止任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(stop.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取集群停止任务详情失败")
	}

	return &responseData.Metadata, nil
}

// UpgradeCluster 集群升级
func (o *OpsRequestProvider) UpgradeCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doUpgradeCluster, metautil.UpdateValWithCompList)
}

// doUpgradeCluster 集群升级
func (o *OpsRequestProvider) doUpgradeCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	cluster, err := coreutil.GetClusterInfo(request, k8sClient)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetClusterError, err)
	}

	upgrade, err := coreutil.CreateUpgradeClusterObject(request, cluster)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		upgrade,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	err = coreutil.CreateCRD(k8sClient, upgrade)
	if err != nil {
		return nil, errors.Wrapf(err, "下发集群升级任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(upgrade.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取集群升级任务详情失败")
	}
	return &responseData.Metadata, nil
}

// ExposeCluster 服务暴露
func (o *OpsRequestProvider) ExposeCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	return o.withMetaDataSync(ctx, request, o.doExposeCluster, nil)
}

// doExposeCluster 服务暴露
func (o *OpsRequestProvider) doExposeCluster(
	ctx *commentity.DbsContext,
	request *coreentity.Request,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	expose, err := coreutil.CreateExposeClusterObject(request)
	if err != nil {
		return nil, err
	}

	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		request,
		expose,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, expose); err != nil {
		return nil, errors.Wrapf(err, "下发服务暴露任务失败")
	}

	// 缓存 expose service 配置，供 ServiceInformer 写入 extra 字段
	if request.Service.ServiceType == corev1.ServiceTypeLoadBalancer {
		if serviceJSON, marshalErr := json.Marshal(request.Service); marshalErr == nil {
			coreutil.StoreExposeExtra(request.Namespace, request.ClusterName, string(serviceJSON))
		}
	}

	responseData, err := coreentity.GetOpsRequestData(expose.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取服务暴露任务详情失败")
	}
	return &responseData.Metadata, nil
}

// ExposeVMStorageInstances 服务暴露
func (o *OpsRequestProvider) ExposeVMStorageInstances(
	ctx *commentity.DbsContext,
	request *coreentity.VMExposeInstanceRequest,
) (*coreentity.Metadata, error) {
	// 转换为通用 Request 复用元数据同步链路
	converted := &coreentity.Request{
		K8sClusterName: request.K8sClusterName,
		Metadata: coreentity.Metadata{
			ClusterName: request.ClusterName,
			Namespace:   request.Namespace,
		},
		BKAdditional: request.BKAdditional,
	}
	return o.withMetaDataSync(ctx, converted, func(
		syncCtx *commentity.DbsContext,
		_ *coreentity.Request,
	) (*coreentity.Metadata, error) {
		return o.doExposeVMStorageInstances(syncCtx, request)
	}, nil)
}

// doExposeVMStorageInstances 服务暴露（vmstorage 实例级）
func (o *OpsRequestProvider) doExposeVMStorageInstances(
	ctx *commentity.DbsContext,
	request *coreentity.VMExposeInstanceRequest,
) (*coreentity.Metadata, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError, err)
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateK8sClientError, err)
	}

	// 校验集群：dbmClusterId 唯一且与请求三元组一致、victoriametrics 标准拓扑
	if err = o.validateVMStorageCluster(request, k8sClusterConfig.ID); err != nil {
		return nil, err
	}
	if err = validateVMStorageCLB(k8sClient, request); err != nil {
		return nil, err
	}
	pods, err := listVMStoragePods(k8sClient, request)
	if err != nil {
		return nil, err
	}

	// 构造批量 OpsRequest 并下发
	expose, err := coreutil.CreateVMExposeInstanceObject(request, pods)
	if err != nil {
		return nil, err
	}
	converted := &coreentity.Request{
		K8sClusterName: request.K8sClusterName,
		Metadata: coreentity.Metadata{
			ClusterName: request.ClusterName,
			Namespace:   request.Namespace,
		},
		BKAdditional: request.BKAdditional,
	}
	if err = metautil.CreateOpsRequestMetaData(
		o.opsRequestProvider,
		o.clusterMetaProvider,
		converted,
		expose,
		ctx.RequestID,
		k8sClusterConfig.ID,
	); err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.CreateMetaDataError, err)
	}

	if err = coreutil.CreateCRD(k8sClient, expose); err != nil {
		return nil, errors.Wrapf(err, "下发 vmstorage 实例暴露任务失败")
	}

	responseData, err := coreentity.GetOpsRequestData(expose.ResourceObject)
	if err != nil {
		return nil, errors.Wrapf(err, "获取服务暴露任务详情失败")
	}
	return &responseData.Metadata, nil
}

// validateVMStorageCluster 校验集群身份及支持的存储类型和拓扑。
func (o *OpsRequestProvider) validateVMStorageCluster(
	request *coreentity.VMExposeInstanceRequest,
	k8sClusterConfigID uint64,
) error {
	clusterEntity, err := o.clusterMetaProvider.FindByParams(&metaentity.ClusterQueryParams{
		DbmClusterID: request.DbmClusterID,
	})
	if err != nil || clusterEntity == nil {
		return dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError,
			fmt.Errorf("dbmClusterId %d 未找到对应集群", request.DbmClusterID))
	}
	if clusterEntity.K8sClusterConfigID != k8sClusterConfigID ||
		clusterEntity.ClusterName != request.ClusterName ||
		clusterEntity.Namespace != request.Namespace {
		return dbserrors.NewK8sDbsError(dbserrors.GetMetaDataError,
			fmt.Errorf("集群身份与 DBS 元数据不一致: dbmClusterId=%d, clusterName=%s, namespace=%s",
				request.DbmClusterID, request.ClusterName, request.Namespace))
	}
	if clusterEntity.AddonInfo == nil || clusterEntity.AddonInfo.AddonType != "victoriametrics" {
		return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
			fmt.Errorf("集群 %s 不是 victoriametrics 集群", request.ClusterName))
	}
	if clusterEntity.TopoName != "cluster" {
		return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
			fmt.Errorf("集群 %s 拓扑 %s 不支持该操作，仅标准集群（cluster）可用",
				request.ClusterName, clusterEntity.TopoName))
	}
	return nil
}

// validateVMStorageCLB 复核 vminsert/vmselect 的共享 CLB 与请求值一致。
func validateVMStorageCLB(k8sClient *commutil.K8sClient, request *coreentity.VMExposeInstanceRequest) error {
	sourceCLB := ""
	for _, componentName := range []string{"vminsert", "vmselect"} {
		suffix := request.SourceServiceSuffix
		if suffix == "" {
			suffix = componentName + "-clb"
		}
		sourceName := request.ClusterName + "-" + componentName + "-" + suffix
		service, getErr := k8sClient.ClientSet.CoreV1().Services(request.Namespace).
			Get(context.TODO(), sourceName, metav1.GetOptions{})
		if getErr != nil {
			return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
				fmt.Errorf("查询源 Service %s 失败: %v", sourceName, getErr))
		}
		clbID, extractErr := coreutil.ExtractVMCLBID(service.Annotations)
		if extractErr != nil {
			return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError, extractErr)
		}
		if clbID == "" {
			return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
				fmt.Errorf("源 Service %s 未绑定 CLB，请稍后重试", sourceName))
		}
		if sourceCLB == "" {
			sourceCLB = clbID
		} else if sourceCLB != clbID {
			return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
				fmt.Errorf("源 Service 的 CLB ID 不一致: %s vs %s", sourceCLB, clbID))
		}
	}
	if sourceCLB != request.LoadBalancerID {
		return dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
			fmt.Errorf("源 Service CLB %s 与请求 loadBalancerId %s 不一致", sourceCLB, request.LoadBalancerID))
	}
	return nil
}

// listVMStoragePods 查询非删除态 vmstorage Pod 并解析 ordinal。
func listVMStoragePods(
	k8sClient *commutil.K8sClient,
	request *coreentity.VMExposeInstanceRequest,
) ([]coreutil.VMStoragePod, error) {
	labelSelector := fmt.Sprintf("%s=%s,%s=%s",
		coreconst.InstanceName, request.ClusterName, coreconst.ComponentName, "vmstorage")
	podList, err := k8sClient.ClientSet.CoreV1().Pods(request.Namespace).
		List(context.TODO(), metav1.ListOptions{LabelSelector: labelSelector})
	if err != nil {
		return nil, dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
			fmt.Errorf("查询 vmstorage Pod 失败: %v", err))
	}
	var pods []coreutil.VMStoragePod
	for _, pod := range podList.Items {
		if pod.DeletionTimestamp != nil {
			continue
		}
		ordinal, parseErr := coreutil.ParseVMStorageOrdinal(pod.Name, request.ClusterName)
		if parseErr != nil {
			return nil, dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError, parseErr)
		}
		pods = append(pods, coreutil.VMStoragePod{PodName: pod.Name, Ordinal: ordinal})
	}
	if len(pods) == 0 {
		return nil, dbserrors.NewK8sDbsError(dbserrors.ExposeClusterError,
			fmt.Errorf("集群 %s 不存在可用的 vmstorage Pod", request.ClusterName))
	}

	return pods, nil
}

// DescribeOpsRequest describe OpsRequest
func (o *OpsRequestProvider) DescribeOpsRequest(request *coreentity.Request) (*coreentity.OpsRequestData, error) {
	k8sClusterConfig, err := o.clusterConfigProvider.FindConfigByName(request.K8sClusterName)
	if err != nil {
		return nil, errors.Wrapf(err, "failed to get k8sClusterConfig")
	}
	k8sClient, err := commutil.NewK8sClient(k8sClusterConfig)

	if err != nil {
		return nil, errors.Wrapf(err, "failed to create k8sClient")
	}
	crd := &coreentity.CustomResourceDefinition{
		ResourceName:         request.OpsRequestName,
		Namespace:            request.Namespace,
		GroupVersionResource: kbtypes.OpsGVR(),
	}
	opsRequest, err := coreutil.GetCRD(k8sClient, crd)
	if err != nil {
		return nil, err
	}

	responseData, err := coreentity.GetOpsRequestData(opsRequest)
	if err != nil {
		return nil, err
	}
	return responseData, nil
}

// validateProvider 验证 OpsRequestProvider 必要字段
func (o *OpsRequestProvider) validateProvider() error {
	if o.opsRequestProvider == nil {
		return fmt.Errorf("missing opsRequestProvider")
	}
	if o.clusterMetaProvider == nil {
		return fmt.Errorf("missing clusterMetaProvider")
	}
	if o.releaseMetaProvider == nil {
		return fmt.Errorf("missing releaseMetaProvider")
	}
	if o.reqRecordProvider == nil {
		return fmt.Errorf("missing reqRecordProvider")
	}
	if o.clusterConfigProvider == nil {
		return fmt.Errorf("missing clusterConfigProvider")
	}
	if o.dbmAPIService == nil {
		return errors.New("dbmAPIService is required")
	}
	return nil
}
