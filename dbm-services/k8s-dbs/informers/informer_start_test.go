package informers

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"k8s-dbs/logger"
	"k8s-dbs/metadata/entity"

	"github.com/stretchr/testify/require"
)

func TestInformerConnectionFailureSource(t *testing.T) {
	api := httptest.NewServer(http.NotFoundHandler())
	t.Cleanup(api.Close)
	cfg := &entity.K8sClusterConfigEntity{ClusterName: "local", APIServerURL: api.URL}
	connections := make(chan struct{}, 1)
	_, err := connectInformerClient(context.Background(), cfg, connections)
	require.ErrorContains(t, err, "failed to connect to the k8sClient")
	source := logger.ErrorSource(err)
	require.Equal(t, "error_source", source.Key)
	fields := source.Value.Group()
	require.Equal(t, "k8s-dbs/common/util.(*K8sClient).VerifyConnectionWithContext", fields[0].Value.String())
	require.Positive(t, fields[2].Value.Int64())
	require.Empty(t, connections)
}

func TestInformerConnectionCancellation(t *testing.T) {
	requested := make(chan struct{}, 1)
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case requested <- struct{}{}:
		default:
		}
		<-r.Context().Done()
	}))
	t.Cleanup(api.Close)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	connections := make(chan struct{}, 1)
	result := make(chan error, 1)
	go func() {
		_, err := connectInformerClient(ctx, &entity.K8sClusterConfigEntity{APIServerURL: api.URL}, connections)
		result <- err
	}()
	select {
	case <-requested:
	case <-time.After(3 * time.Second):
		t.Fatal("connection verification did not start")
	}
	cancel()
	select {
	case err := <-result:
		require.ErrorIs(t, err, context.Canceled)
	case <-time.After(3 * time.Second):
		t.Fatal("connection verification did not stop")
	}
	require.Empty(t, connections)
}

func TestInformerConnectionSlotCancellation(t *testing.T) {
	connections := make(chan struct{}, 1)
	connections <- struct{}{}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, err := connectInformerClient(ctx, &entity.K8sClusterConfigEntity{}, connections)
	require.ErrorIs(t, err, context.Canceled)
	require.Len(t, connections, 1)
}
