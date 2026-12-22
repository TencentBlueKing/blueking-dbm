package informers

import (
	"context"
	"sync"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/watch"
	"k8s.io/client-go/tools/cache"
)

type resourceListFunc func(context.Context, metav1.ListOptions) (runtime.Object, error)
type resourceWatchFunc func(context.Context, metav1.ListOptions) (watch.Interface, error)

// requestBoundInformer 将 LIST/WATCH 请求绑定到 Run 的生命周期。
// client-go v0.29 的默认 factory 使用 context.TODO，且 Reflector 不等待被中断的 LIST。
type requestBoundInformer struct {
	cache.SharedIndexInformer
	ctx      context.Context
	cancel   context.CancelFunc
	list     resourceListFunc
	watch    resourceWatchFunc
	mu       sync.Mutex
	stopped  bool
	requests sync.WaitGroup
}

func newRequestBoundInformer(
	ctx context.Context,
	object runtime.Object,
	list resourceListFunc,
	watchResource resourceWatchFunc,
	handler cache.ResourceEventHandler,
) (*requestBoundInformer, error) {
	requestCtx, cancel := context.WithCancel(ctx)
	informer := &requestBoundInformer{ctx: requestCtx, cancel: cancel, list: list, watch: watchResource}
	informer.SharedIndexInformer = cache.NewSharedIndexInformer(informer, object, 30*time.Second,
		cache.Indexers{cache.NamespaceIndex: cache.MetaNamespaceIndexFunc})
	if _, err := informer.AddEventHandler(handler); err != nil {
		cancel()
		return nil, err
	}
	return informer, nil
}

func (i *requestBoundInformer) beginRequest() error {
	i.mu.Lock()
	defer i.mu.Unlock()
	if i.stopped {
		return context.Canceled
	}
	if err := i.ctx.Err(); err != nil {
		return err
	}
	i.requests.Add(1)
	return nil
}

func (i *requestBoundInformer) List(options metav1.ListOptions) (runtime.Object, error) {
	if err := i.beginRequest(); err != nil {
		return nil, err
	}
	defer i.requests.Done()
	return i.list(i.ctx, options)
}

func (i *requestBoundInformer) Watch(options metav1.ListOptions) (watch.Interface, error) {
	if err := i.beginRequest(); err != nil {
		return nil, err
	}
	defer i.requests.Done()
	return i.watch(i.ctx, options)
}

func (i *requestBoundInformer) Run(stop <-chan struct{}) {
	finished := make(chan struct{})
	cancelled := make(chan struct{})
	go func() {
		defer close(cancelled)
		select {
		case <-stop:
		case <-finished:
		}
		i.mu.Lock()
		i.stopped = true
		i.cancel()
		i.mu.Unlock()
	}()
	defer func() {
		close(finished)
		<-cancelled
		i.requests.Wait()
	}()
	i.SharedIndexInformer.Run(stop)
}
