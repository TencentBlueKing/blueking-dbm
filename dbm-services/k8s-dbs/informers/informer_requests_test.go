package informers

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"testing/synctest"
	"time"

	"github.com/stretchr/testify/require"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/watch"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/cache"
)

func TestInformerCancelsPendingHTTPRequests(t *testing.T) {
	for _, kind := range []string{"service", "dynamic"} {
		for _, pending := range []string{"list", "watch"} {
			t.Run(kind+"-"+pending, func(t *testing.T) {
				requested := make(chan struct{}, 1)
				cancelled := make(chan struct{}, 1)
				releaseServer := make(chan struct{})
				api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					if pending == "watch" && r.URL.Query().Get("watch") != "true" {
						w.Header().Set("Content-Type", "application/json")
						if kind == "service" {
							fmt.Fprint(w, `{"apiVersion":"v1","kind":"ServiceList","metadata":{"resourceVersion":"1"},"items":[]}`)
						} else {
							fmt.Fprint(w, `{"apiVersion":"example.test/v1","kind":"ClusterList","metadata":{"resourceVersion":"1"},"items":[]}`)
						}
						return
					}
					select {
					case requested <- struct{}{}:
					default:
					}
					select {
					case <-r.Context().Done():
						select {
						case cancelled <- struct{}{}:
						default:
						}
					case <-releaseServer:
					}
				}))
				defer api.Close()
				defer close(releaseServer)
				ctx, cancel := context.WithCancel(context.Background())
				defer cancel()
				result := make(chan error, 1)
				config := &rest.Config{Host: api.URL}
				if kind == "service" {
					client, err := kubernetes.NewForConfig(config)
					require.NoError(t, err)
					service := NewServiceInformer(managerConfig(1), nil, nil)
					go func() { result <- service.startWithClient(ctx, client) }()
				} else {
					client, err := dynamic.NewForConfig(config)
					require.NoError(t, err)
					gvr := schema.GroupVersionResource{Group: "example.test", Version: "v1", Resource: "clusters"}
					go func() { result <- DoStart(ctx, gvr, client, cache.ResourceEventHandlerFuncs{}, "test") }()
				}
				select {
				case <-requested:
				case <-time.After(3 * time.Second):
					t.Fatal("LIST/WATCH request was not made")
				}
				cancel()
				select {
				case <-cancelled:
				case <-time.After(3 * time.Second):
					t.Fatal("pending HTTP request was not cancelled")
				}
				select {
				case err := <-result:
					if err != nil {
						require.ErrorIs(t, err, context.Canceled)
					}
				case <-time.After(3 * time.Second):
					t.Fatal("informer did not stop")
				}
			})
		}
	}
}

func TestRequestBoundInformerWaitsForListAfterSyncTimeout(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cancelled := make(chan struct{})
		release := make(chan struct{})
		defer func() {
			select {
			case <-release:
			default:
				close(release)
			}
		}()
		informer, err := newRequestBoundInformer(context.Background(), &corev1.Service{},
			func(ctx context.Context, _ metav1.ListOptions) (runtime.Object, error) {
				<-ctx.Done()
				close(cancelled)
				<-release
				return nil, ctx.Err()
			},
			func(context.Context, metav1.ListOptions) (watch.Interface, error) {
				return watch.NewRaceFreeFake(), nil
			}, cache.ResourceEventHandlerFuncs{})
		require.NoError(t, err)
		result := make(chan error, 1)
		go func() { result <- runSharedInformer(context.Background(), informer, "test", time.Second) }()
		synctest.Wait()
		time.Sleep(time.Second)
		synctest.Wait()
		select {
		case <-cancelled:
		default:
			t.Fatal("sync timeout did not cancel LIST")
		}
		require.Empty(t, result)
		close(release)
		synctest.Wait()
		require.Len(t, result, 1)
		require.ErrorContains(t, <-result, "cache sync timed out")
		_, err = informer.List(metav1.ListOptions{})
		require.ErrorIs(t, err, context.Canceled)
		_, err = informer.Watch(metav1.ListOptions{})
		require.ErrorIs(t, err, context.Canceled)
	})
}
