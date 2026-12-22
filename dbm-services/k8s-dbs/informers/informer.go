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
	"time"

	commutil "k8s-dbs/common/util"
	"k8s-dbs/core/util"
	metadbaccess "k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	metaprovider "k8s-dbs/metadata/provider"
	routerutil "k8s-dbs/router/util"

	"github.com/pkg/errors"
	"golang.org/x/sync/errgroup"
	"k8s.io/client-go/dynamic"
)

const maxConcurrentK8sClientInitializations = 4

// StartInformers 异步启动动态管理器，返回全部 informer 停止后的完成信号。
func StartInformers(ctx context.Context) <-chan struct{} {
	k8sClusterConfigProvider := metaprovider.
		GetK8sClusterConfigProvider(metadbaccess.GetK8sClusterConfigDbAccess(util.Db.DbsGormDb))
	opsMetaProvider := metaprovider.
		GetK8sCrdOpsRequestProvider(metadbaccess.GetOpsRequestDbAccess(util.Db.DbsGormDb))
	clusterMetaProvider := routerutil.BuildClusterMetaProvider(util.Db.DbsGormDb)
	componentMetaProvider := metaprovider.
		GetK8sCrdComponentProvider(metadbaccess.GetComponentDbAccess(util.Db.DbsGormDb))
	clusterServiceProvider := metaprovider.
		GetK8sClusterServiceProvider(metadbaccess.GetClusterServiceDbAccess(util.Db.DbsGormDb))

	connections := make(chan struct{}, maxConcurrentK8sClientInitializations)
	run := func(ctx context.Context, config *metaentity.K8sClusterConfigEntity) error {
		client, err := connectInformerClient(ctx, config, connections)
		if err != nil {
			return err
		}
		cluster := NewClusterInformer(config, clusterMetaProvider)
		ops := NewOpsRequestInformer(config, clusterMetaProvider, opsMetaProvider)
		component := NewComponentInformer(config, clusterMetaProvider, componentMetaProvider)
		service := NewServiceInformer(config, clusterMetaProvider, clusterServiceProvider)
		return runInformerGroup(ctx,
			func(ctx context.Context) error { return cluster.Start(ctx, client.DynamicClient) },
			func(ctx context.Context) error { return ops.Start(ctx, client.DynamicClient) },
			func(ctx context.Context) error { return component.Start(ctx, client.DynamicClient) },
			func(ctx context.Context) error { return service.startWithClient(ctx, client.ClientSet) },
		)
	}
	manager := newInformerManager(k8sClusterConfigProvider.ListActiveConfigs, run)
	done := make(chan struct{})
	go func() {
		defer close(done)
		manager.Run(ctx)
	}()
	return done
}

// DbsInformerStarter 定义动态资源 informer 的启动方法。
type DbsInformerStarter interface {
	Start(ctx context.Context, client dynamic.Interface) error
}

func connectInformerClient(
	ctx context.Context,
	config *metaentity.K8sClusterConfigEntity,
	connections chan struct{},
) (*commutil.K8sClient, error) {
	select {
	case connections <- struct{}{}:
		defer func() { <-connections }()
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	connectCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	return commutil.NewK8sClientWithContext(connectCtx, config)
}

func runInformerGroup(ctx context.Context, starters ...func(context.Context) error) error {
	group, groupCtx := errgroup.WithContext(ctx)
	for _, start := range starters {
		group.Go(func() error {
			err := start(groupCtx)
			if err == nil && groupCtx.Err() == nil {
				return errors.New("informer exited unexpectedly")
			}
			return err
		})
	}
	return group.Wait()
}
