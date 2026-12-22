package informers

import (
	"context"
	"errors"
	"testing"
	"testing/synctest"
	"time"

	"github.com/stretchr/testify/require"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/watch"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	"k8s.io/client-go/kubernetes/fake"
	k8stesting "k8s.io/client-go/testing"
	"k8s.io/client-go/tools/cache"
)

type lifecycleInformer struct {
	run    func(<-chan struct{})
	synced bool
}

func (i lifecycleInformer) Run(stop <-chan struct{}) { i.run(stop) }
func (i lifecycleInformer) HasSynced() bool          { return i.synced }

func TestRunSharedInformerWaitsForCleanup(t *testing.T) {
	for _, mode := range []string{"sync-timeout", "cancel-before-sync", "cancel-after-sync"} {
		t.Run(mode, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				stopping := make(chan struct{})
				release := make(chan struct{})
				ctx, cancel := context.WithCancel(context.Background())
				defer cancel()
				defer func() {
					select {
					case <-release:
					default:
						close(release)
					}
				}()
				informer := lifecycleInformer{
					synced: mode == "cancel-after-sync",
					run: func(stop <-chan struct{}) {
						<-stop
						close(stopping)
						<-release
					},
				}
				result := make(chan error, 1)
				go func() { result <- runSharedInformer(ctx, informer, "test", time.Second) }()
				synctest.Wait()
				if mode == "sync-timeout" {
					time.Sleep(time.Second)
				} else {
					cancel()
				}
				synctest.Wait()
				select {
				case <-stopping:
				default:
					t.Fatal("Run was not cancelled")
				}
				require.Empty(t, result)
				close(release)
				synctest.Wait()
				require.Len(t, result, 1)
				err := <-result
				switch mode {
				case "sync-timeout":
					require.ErrorContains(t, err, "cache sync timed out")
				case "cancel-before-sync":
					require.ErrorIs(t, err, context.Canceled)
				default:
					require.NoError(t, err)
				}
			})
		})
	}
}

func TestRunSharedInformerUnexpectedExit(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		err := runSharedInformer(context.Background(), lifecycleInformer{run: func(<-chan struct{}) {}}, "test", time.Minute)
		require.ErrorContains(t, err, "informer exited before cache sync")
	})
}

func TestRunInformerGroupCancelsAndWaitsOnFailure(t *testing.T) {
	for _, unexpectedExit := range []bool{false, true} {
		name := "error"
		if unexpectedExit {
			name = "unexpected-exit"
		}
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				started := make(chan struct{})
				stopping := make(chan struct{})
				release := make(chan struct{})
				defer func() {
					select {
					case <-release:
					default:
						close(release)
					}
				}()
				failure := errors.New("failed to start")
				result := make(chan error, 1)
				go func() {
					result <- runInformerGroup(context.Background(),
						func(context.Context) error {
							<-started
							if unexpectedExit {
								return nil
							}
							return failure
						},
						func(ctx context.Context) error {
							close(started)
							<-ctx.Done()
							close(stopping)
							<-release
							return nil
						},
					)
				}()
				synctest.Wait()
				select {
				case <-stopping:
				default:
					t.Fatal("sibling informer was not cancelled")
				}
				require.Empty(t, result)
				close(release)
				synctest.Wait()
				require.Len(t, result, 1)
				err := <-result
				if unexpectedExit {
					require.ErrorContains(t, err, "informer exited unexpectedly")
				} else {
					require.ErrorIs(t, err, failure)
				}
			})
		})
	}
}

func TestServiceInformerStopsWatch(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		client := fake.NewSimpleClientset()
		watcher := watch.NewRaceFreeFake()
		client.PrependWatchReactor("services", k8stesting.DefaultWatchReactor(watcher, nil))
		ctx, cancel := context.WithCancel(context.Background())
		defer func() { cancel(); synctest.Wait() }()
		result := make(chan error, 1)
		service := NewServiceInformer(managerConfig(1), nil, nil)
		go func() { result <- service.startWithClient(ctx, client) }()
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		var lists, watches int
		for _, action := range client.Actions() {
			switch action.GetVerb() {
			case "list":
				lists++
				require.Empty(t, action.GetNamespace())
				require.Equal(t, "app.kubernetes.io/managed-by=kubeblocks",
					action.(k8stesting.ListAction).GetListRestrictions().Labels.String())
			case "watch":
				watches++
			}
		}
		require.Positive(t, lists)
		require.Positive(t, watches)
		cancel()
		synctest.Wait()
		require.Len(t, result, 1)
		require.NoError(t, <-result)
		require.True(t, watcher.IsStopped())
	})
}

func TestDynamicInformerStopsWatch(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		gvr := schema.GroupVersionResource{Group: "example.test", Version: "v1", Resource: "clusters"}
		client := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
			map[schema.GroupVersionResource]string{gvr: "ClusterList"})
		watcher := watch.NewRaceFreeFake()
		client.PrependWatchReactor("clusters", k8stesting.DefaultWatchReactor(watcher, nil))
		ctx, cancel := context.WithCancel(context.Background())
		defer func() { cancel(); synctest.Wait() }()
		result := make(chan error, 1)
		go func() { result <- DoStart(ctx, gvr, client, cache.ResourceEventHandlerFuncs{}, "test") }()
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		var watches int
		for _, action := range client.Actions() {
			if action.GetVerb() == "watch" {
				watches++
			}
		}
		require.Positive(t, watches)
		cancel()
		synctest.Wait()
		require.Len(t, result, 1)
		require.NoError(t, <-result)
		require.True(t, watcher.IsStopped())
	})
}
