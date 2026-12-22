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
	"time"

	"github.com/pkg/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/tools/cache"
)

// DoStart 启动 Informer 具体实现
func DoStart(
	ctx context.Context,
	resourceGVR schema.GroupVersionResource,
	client dynamic.Interface,
	handler cache.ResourceEventHandler,
	informerName string,
) error {
	slog.Info(fmt.Sprintf("Starting %s Informer...", informerName), "resource", resourceGVR.String())
	resource := client.Resource(resourceGVR).Namespace(metav1.NamespaceAll)
	informer, err := newRequestBoundInformer(ctx, &unstructured.Unstructured{},
		func(ctx context.Context, options metav1.ListOptions) (runtime.Object, error) {
			return resource.List(ctx, options)
		}, resource.Watch, handler)

	if err != nil {
		return errors.Wrapf(err, "%s: failed to add event handler", informerName)
	}

	return runSharedInformer(ctx, informer, informerName, 60*time.Second)
}

type runnableInformer interface {
	Run(<-chan struct{})
	HasSynced() bool
}

func runSharedInformer(ctx context.Context, informer runnableInformer, name string, syncTimeout time.Duration) error {
	runCtx, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() {
		defer close(done)
		defer cancel()
		informer.Run(runCtx.Done())
	}()
	defer func() {
		cancel()
		<-done
	}()

	syncCtx, syncCancel := context.WithTimeout(runCtx, syncTimeout)
	defer syncCancel()
	if !cache.WaitForCacheSync(syncCtx.Done(), informer.HasSynced) {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if errors.Is(syncCtx.Err(), context.DeadlineExceeded) {
			return errors.Errorf("%s: cache sync timed out after %s", name, syncTimeout)
		}
		return errors.Errorf("%s: informer exited before cache sync", name)
	}
	syncCancel()
	slog.Info("Informer started and cache synced", "informer", name)
	ticker := time.NewTicker(5 * time.Minute)
	defer ticker.Stop()
	for {
		select {
		case <-runCtx.Done():
			if ctx.Err() == nil {
				return errors.Errorf("%s: informer exited unexpectedly", name)
			}
			slog.Info("Shutting down informer", "informer", name)
			return nil
		case <-ticker.C:
			if !informer.HasSynced() {
				slog.Warn("Informer cache lost sync", "informer", name)
			}
		}
	}
}
