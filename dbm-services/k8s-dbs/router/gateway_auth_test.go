package router_test

import (
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	commmetric "dbm-services/common/go-pubpkg/apm/metric"
	"k8s-dbs/config"
	"k8s-dbs/middleware"
	"k8s-dbs/router"
	_ "k8s-dbs/router/core"
	_ "k8s-dbs/router/dataweb"
	_ "k8s-dbs/router/metadata"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

type forbiddenBody struct{ t *testing.T }

func (b forbiddenBody) Read(_ []byte) (int, error) {
	b.t.Fatal("unauthenticated request read body")
	return 0, nil
}
func (b forbiddenBody) Close() error { return nil }

func TestGatewayAuthenticationCoversHTTPRoutes(t *testing.T) {
	gin.SetMode(gin.TestMode)
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	require.NoError(t, err)
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	require.NoError(t, err)
	verifier, err := middleware.NewGatewayJWTVerifier(config.GatewayJWTConfig{
		PublicKeyB64: base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der})),
	})
	require.NoError(t, err)
	r := gin.New()
	r.Use(verifier.Middleware())
	commmetric.NewPrometheus("gateway_route_test").SetMetricsPath(r)
	router.BuildRouter(r, nil)
	public := map[string]bool{
		"GET /metrics":              true,
		"GET /v4/dbs/metrics":       true,
		"GET /v4/dbs/common/health": true,
	}
	covered := make(map[string]bool)
	businessCount := 0
	for _, route := range r.Routes() {
		name := route.Method + " " + route.Path
		covered[name] = true
		if public[name] {
			continue
		}
		businessCount++
		t.Run(name, func(t *testing.T) {
			segments := strings.Split(route.Path, "/")
			for i, segment := range segments {
				if strings.HasPrefix(segment, ":") || strings.HasPrefix(segment, "*") {
					segments[i] = "1"
				}
			}
			path := strings.Join(segments, "/")
			for _, token := range []string{"", "invalid.jwt.value"} {
				req := httptest.NewRequest(route.Method, path, nil)
				req.Body = forbiddenBody{t}
				if token != "" {
					req.Header.Set("X-Bkapi-JWT", token)
				}
				w := httptest.NewRecorder()
				r.ServeHTTP(w, req)
				require.Equal(t, http.StatusUnauthorized, w.Code, w.Body.String())
			}
		})
	}
	require.Greater(t, businessCount, 20, "business routers must be imported")
	require.True(t, covered["POST /v4/dbs/cluster/create"])
	require.True(t, covered["POST /v4/dbs/metadata/k8s_cluster_config"])
	for name := range public {
		require.True(t, covered[name], "missing public route: "+name)
		parts := strings.SplitN(name, " ", 2)
		w := httptest.NewRecorder()
		r.ServeHTTP(w, httptest.NewRequest(parts[0], parts[1], nil))
		require.Equal(t, http.StatusOK, w.Code, name)
	}
	t.Logf("checked %d protected HTTP routes and %d public routes", businessCount, len(public))
}
