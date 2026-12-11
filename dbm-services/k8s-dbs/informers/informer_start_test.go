package informers

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"

	"k8s-dbs/metadata/entity"

	"github.com/stretchr/testify/require"
)

func TestInformerConnectionFailureSource(t *testing.T) {
	api := httptest.NewServer(http.NotFoundHandler())
	t.Cleanup(api.Close)
	var output bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&output, &slog.HandlerOptions{AddSource: true})))
	t.Cleanup(func() { slog.SetDefault(previous) })

	cfg := &entity.K8sClusterConfigEntity{ClusterName: "local", APIServerURL: api.URL}
	startGenericInformer(context.Background(), cfg, nil, "clusterInformer")

	var failures int
	for _, line := range bytes.Split(bytes.TrimSpace(output.Bytes()), []byte("\n")) {
		var record struct {
			Level       string
			Error       string
			Source      slog.Source
			ErrorSource slog.Source `json:"error_source"`
		}
		require.NoError(t, json.Unmarshal(line, &record))
		if record.Level != "ERROR" {
			continue
		}
		failures++
		require.Contains(t, record.Error, "failed to connect to the k8sClient")
		require.Equal(t, "k8s-dbs/informers.startGenericInformer", record.Source.Function)
		require.Equal(t, "k8s-dbs/common/util.(*K8sClient).VerifyConnection", record.ErrorSource.Function)
		require.Positive(t, record.ErrorSource.Line)
	}
	require.Equal(t, 1, failures)
}
