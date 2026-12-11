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

package informers

import (
	"context"
	"fmt"
	"log/slog"

	commconst "k8s-dbs/common/constant"
	"k8s-dbs/common/types"
	"k8s-dbs/logger"
	metaentity "k8s-dbs/metadata/entity"
	metaprovider "k8s-dbs/metadata/provider"

	kbtypes "github.com/apecloud/kbcli/pkg/types"
	opv1 "github.com/apecloud/kubeblocks/apis/operations/v1alpha1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/client-go/dynamic/dynamicinformer"
	"k8s.io/client-go/tools/cache"
)

// OpsRequestInformer OpsRequest informer 结构体
type OpsRequestInformer struct {
	k8sClusterConfig       *metaentity.K8sClusterConfigEntity
	clusterMetaProvider    metaprovider.K8sCrdClusterProvider
	opsRequestMetaProvider metaprovider.K8sCrdOpsRequestProvider
}

// NewOpsRequestInformer OpsRequest informer 构造函数
func NewOpsRequestInformer(
	k8sClusterConfig *metaentity.K8sClusterConfigEntity,
	clusterMetaProvider metaprovider.K8sCrdClusterProvider,
	opsRequestMetaProvider metaprovider.K8sCrdOpsRequestProvider,
) *OpsRequestInformer {
	return &OpsRequestInformer{
		k8sClusterConfig:       k8sClusterConfig,
		clusterMetaProvider:    clusterMetaProvider,
		opsRequestMetaProvider: opsRequestMetaProvider,
	}
}

// Start 启动
func (o *OpsRequestInformer) Start(
	ctx context.Context,
	factory dynamicinformer.DynamicSharedInformerFactory,
) error {
	slog.Info("Starting OpsRequestInformer...", "k8sClusterName", o.k8sClusterConfig.ClusterName)
	handler := cache.ResourceEventHandlerFuncs{
		UpdateFunc: o.OnUpdate,
	}
	if err := DoStart(
		ctx,
		kbtypes.OpsGVR(),
		factory,
		handler,
		"OpsRequestInformer",
	); err != nil {
		return err
	}
	slog.Info("Shutting down informer...", "k8sClusterName", o.k8sClusterConfig.ClusterName)
	return nil
}

// OnUpdate 处理 opsRequest 更新事件
func (o *OpsRequestInformer) OnUpdate(_, newObj interface{}) {
	newUnstructured, ok := newObj.(*unstructured.Unstructured)
	if !ok || newUnstructured == nil {
		slog.Error("OpsRequestInformer: expected newObj to be *unstructured.Unstructured",
			"objectType", fmt.Sprintf("%T", newObj))
		return
	}

	var newOpsRequest opv1.OpsRequest
	if err := runtime.
		DefaultUnstructuredConverter.FromUnstructured(newUnstructured.Object, &newOpsRequest); err != nil {
		slog.Error("failed to convert newObj to OpsRequest", "opsRequestName", newUnstructured.GetName(),
			"namespace", newUnstructured.GetNamespace(), "error", err)
		return
	}
	clusterName := newOpsRequest.Spec.ClusterName
	opsRequestName := newOpsRequest.GetName()
	nameSpace := newOpsRequest.GetNamespace()
	status := newOpsRequest.Status
	completionTime := status.CompletionTimestamp
	clusterEntity := findCallbackCluster(o.clusterMetaProvider, o.k8sClusterConfig.ID, clusterName, nameSpace,
		slog.String("opsRequestName", opsRequestName))
	if clusterEntity == nil {
		return
	}
	opsRequestEntities, err := o.opsRequestMetaProvider.FindOpsRequestByParams(&metaentity.OpsRequestQueryParams{
		CrdClusterID:       clusterEntity.ID,
		K8sClusterConfigID: o.k8sClusterConfig.ID,
		OpsRequestName:     opsRequestName,
	})
	if err != nil {
		slog.Error("failed to find opsRequest", "opsRequestName", opsRequestName, "crdClusterId", clusterEntity.ID,
			"error", err, logger.ErrorSource(err))
		return
	}
	if len(opsRequestEntities) == 0 {
		slog.Debug("opsRequest not found, skipping", "opsRequestName", opsRequestName, "crdClusterId", clusterEntity.ID)
		return
	}
	if len(opsRequestEntities) > 1 {
		slog.Warn("multiple opsRequests found", "opsRequestName", opsRequestName, "crdClusterId", clusterEntity.ID,
			"count", len(opsRequestEntities))
		return
	}
	opsRequestEntity := opsRequestEntities[0]
	if opsRequestEntity.Status != string(status.Phase) {
		slog.Info("opsRequest entity status changed", "opsRequestName", opsRequestName,
			"clusterName", clusterName, "oldPhase", opsRequestEntity.Status, "newPhase", status.Phase)
		opsRequestEntity.Status = string(status.Phase)
		opsRequestEntity.UpdatedBy = commconst.SystemUser
		if !completionTime.IsZero() {
			t := types.JSONDatetime(completionTime.Time)
			opsRequestEntity.CompletedAt = &t
		}
		_, err = o.opsRequestMetaProvider.UpdateOpsRequest(opsRequestEntity)
		if err != nil {
			slog.Error("failed to update opsRequest entity", "opsRequestName", opsRequestName,
				"clusterName", clusterName, "crdClusterId", clusterEntity.ID,
				"error", metadataUpdateCause(err), logger.ErrorSource(err))
			return
		}
	}
}
