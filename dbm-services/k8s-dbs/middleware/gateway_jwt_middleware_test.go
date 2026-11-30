package middleware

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
	"time"

	commmetric "dbm-services/common/go-pubpkg/apm/metric"
	"k8s-dbs/common/api"
	"k8s-dbs/config"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
	"github.com/stretchr/testify/require"
	"go.uber.org/zap"
)

const gatewayTestNow = int64(1700000000)

func newTestGateway(t *testing.T) (*GatewayJWTVerifier, *rsa.PrivateKey) {
	t.Helper()
	gin.SetMode(gin.TestMode)
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	require.NoError(t, err)
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	require.NoError(t, err)
	cfg := config.GatewayJWTConfig{PublicKeyB64: base64.StdEncoding.EncodeToString(pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: der}))}
	verifier, err := newGatewayJWTVerifier(cfg, func() time.Time { return time.Unix(gatewayTestNow, 0) })
	require.NoError(t, err)
	return verifier, key
}

func gatewayTestClaims() jwt.MapClaims {
	return jwt.MapClaims{
		"exp":  gatewayTestNow + 300,
		"app":  map[string]interface{}{"app_code": "app1", "verified": true},
		"user": map[string]interface{}{"username": "user1", "verified": true},
	}
}

func signGatewayToken(t *testing.T, claims jwt.MapClaims, key interface{}, method jwt.SigningMethod) string {
	t.Helper()
	token, err := jwt.NewWithClaims(method, claims).SignedString(key)
	require.NoError(t, err)
	return token
}

type unreadGatewayBody struct{ read bool }

func (b *unreadGatewayBody) Read(_ []byte) (int, error) {
	b.read = true
	panic("body must not be read")
}
func (b *unreadGatewayBody) Close() error { return nil }

func TestGatewayJWTValidation(t *testing.T) {
	verifier, key := newTestGateway(t)
	cases := []struct {
		name     string
		mutate   func(jwt.MapClaims)
		status   int
		identity GatewayIdentity
	}{
		{"valid", func(jwt.MapClaims) {}, 200, GatewayIdentity{AppCode: "app1"}},
		{"user only", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["verified"] = false }, 401, GatewayIdentity{}},
		{"app only", func(c jwt.MapClaims) { c["user"].(map[string]interface{})["verified"] = false }, 200, GatewayIdentity{AppCode: "app1"}},
		{"missing exp", func(c jwt.MapClaims) { delete(c, "exp") }, 401, GatewayIdentity{}},
		{"null exp", func(c jwt.MapClaims) { c["exp"] = nil }, 401, GatewayIdentity{}},
		{"string exp", func(c jwt.MapClaims) { c["exp"] = "1700000300" }, 401, GatewayIdentity{}},
		{"expired", func(c jwt.MapClaims) { c["exp"] = gatewayTestNow - 61 }, 401, GatewayIdentity{}},
		{"expiry boundary", func(c jwt.MapClaims) { c["exp"] = gatewayTestNow - 60 }, 401, GatewayIdentity{}},
		{"expiry leeway", func(c jwt.MapClaims) { c["exp"] = gatewayTestNow - 59 }, 200, GatewayIdentity{AppCode: "app1"}},
		{"future nbf", func(c jwt.MapClaims) { c["nbf"] = gatewayTestNow + 61 }, 401, GatewayIdentity{}},
		{"nbf boundary", func(c jwt.MapClaims) { c["nbf"] = gatewayTestNow + 60 }, 200, GatewayIdentity{AppCode: "app1"}},
		{"invalid nbf", func(c jwt.MapClaims) { c["nbf"] = "tomorrow" }, 401, GatewayIdentity{}},
		{"null nbf", func(c jwt.MapClaims) { c["nbf"] = nil }, 401, GatewayIdentity{}},
		{"future iat allowed", func(c jwt.MapClaims) { c["iat"] = gatewayTestNow + 300 }, 200, GatewayIdentity{AppCode: "app1"}},
		{"invalid iat", func(c jwt.MapClaims) { c["iat"] = true }, 401, GatewayIdentity{}},
		{"issuer not matched", func(c jwt.MapClaims) { c["iss"] = "gateway" }, 200, GatewayIdentity{AppCode: "app1"}},
		{"invalid issuer", func(c jwt.MapClaims) { c["iss"] = 1 }, 401, GatewayIdentity{}},
		{"audience", func(c jwt.MapClaims) { c["aud"] = "other-service" }, 401, GatewayIdentity{}},
		{"empty audience", func(c jwt.MapClaims) { c["aud"] = []string{} }, 401, GatewayIdentity{}},
		{"null audience", func(c jwt.MapClaims) { c["aud"] = nil }, 401, GatewayIdentity{}},
		{"unverified", func(c jwt.MapClaims) {
			c["app"].(map[string]interface{})["verified"] = false
			c["user"].(map[string]interface{})["verified"] = false
		}, 401, GatewayIdentity{}},
		{"empty verified user ignored", func(c jwt.MapClaims) { c["user"].(map[string]interface{})["username"] = " " }, 200, GatewayIdentity{AppCode: "app1"}},
		{"missing user ignored", func(c jwt.MapClaims) { delete(c, "user") }, 200, GatewayIdentity{AppCode: "app1"}},
		{"null user ignored", func(c jwt.MapClaims) { c["user"] = nil }, 200, GatewayIdentity{AppCode: "app1"}},
		{"invalid user ignored", func(c jwt.MapClaims) { c["user"] = "unused" }, 200, GatewayIdentity{AppCode: "app1"}},
		{"missing user flag ignored", func(c jwt.MapClaims) { delete(c["user"].(map[string]interface{}), "verified") }, 200, GatewayIdentity{AppCode: "app1"}},
		{"string user flag ignored", func(c jwt.MapClaims) { c["user"].(map[string]interface{})["verified"] = "true" }, 200, GatewayIdentity{AppCode: "app1"}},
		{"numeric user ignored", func(c jwt.MapClaims) { c["user"].(map[string]interface{})["username"] = 42 }, 200, GatewayIdentity{AppCode: "app1"}},
		{"empty app code", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["app_code"] = "" }, 401, GatewayIdentity{}},
		{"blank app code", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["app_code"] = " \t" }, 401, GatewayIdentity{}},
		{"missing app code", func(c jwt.MapClaims) { delete(c["app"].(map[string]interface{}), "app_code") }, 401, GatewayIdentity{}},
		{"numeric app code", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["app_code"] = 42 }, 401, GatewayIdentity{}},
		{"missing app", func(c jwt.MapClaims) { delete(c, "app") }, 401, GatewayIdentity{}},
		{"null app", func(c jwt.MapClaims) { c["app"] = nil }, 401, GatewayIdentity{}},
		{"invalid app", func(c jwt.MapClaims) { c["app"] = "app1" }, 401, GatewayIdentity{}},
		{"missing app flag", func(c jwt.MapClaims) { delete(c["app"].(map[string]interface{}), "verified") }, 401, GatewayIdentity{}},
		{"string app flag", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["verified"] = "true" }, 401, GatewayIdentity{}},
		{"null app flag", func(c jwt.MapClaims) { c["app"].(map[string]interface{})["verified"] = nil }, 401, GatewayIdentity{}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			claims := gatewayTestClaims()
			tc.mutate(claims)
			r := gin.New()
			called := false
			var identity GatewayIdentity
			r.Use(verifier.Middleware())
			r.POST("/business", func(c *gin.Context) {
				called = true
				var ok bool
				identity, ok = GetGatewayIdentity(c)
				require.True(t, ok)
				c.Status(200)
			})
			req := httptest.NewRequest("POST", "/business", nil)
			req.Header.Set(gatewayJWTHeader, signGatewayToken(t, claims, key, jwt.SigningMethodRS512))
			body := &unreadGatewayBody{}
			req.Body = body
			w := httptest.NewRecorder()
			r.ServeHTTP(w, req)
			require.Equal(t, tc.status, w.Code, w.Body.String())
			require.Equal(t, tc.status == 200, called)
			require.Equal(t, tc.identity, identity)
			require.False(t, body.read)
			require.NotContains(t, w.Body.String(), req.Header.Get(gatewayJWTHeader))
		})
	}
}

func TestGatewayJWTRejectsHeadersAndSignatures(t *testing.T) {
	verifier, key := newTestGateway(t)
	_, other := newTestGateway(t)
	valid := signGatewayToken(t, gatewayTestClaims(), key, jwt.SigningMethodRS512)
	cases := map[string][]string{
		"missing": nil, "empty": {""}, "blank": {" "}, "duplicate": {valid, valid},
		"comma joined": {valid + "," + valid}, "too long": {strings.Repeat("x", maxGatewayJWTSize+1)},
		"malformed": {"bad.token.value"}, "bearer": {"Bearer " + valid}, "padding": {valid + " "},
		"wrong key": {signGatewayToken(t, gatewayTestClaims(), other, jwt.SigningMethodRS512)},
		"RS256":     {signGatewayToken(t, gatewayTestClaims(), key, jwt.SigningMethodRS256)},
		"HS512":     {signGatewayToken(t, gatewayTestClaims(), []byte("not-a-public-key"), jwt.SigningMethodHS512)},
		"none":      {signGatewayToken(t, gatewayTestClaims(), jwt.UnsafeAllowNoneSignatureType, jwt.SigningMethodNone)},
	}
	for name, values := range cases {
		t.Run(name, func(t *testing.T) {
			r := gin.New()
			r.Use(verifier.Middleware())
			r.GET("/business", func(c *gin.Context) { t.Fatal("rejected request reached handler") })
			req := httptest.NewRequest("GET", "/business", nil)
			for _, value := range values {
				req.Header.Add(gatewayJWTHeader, value)
			}
			w := httptest.NewRecorder()
			r.ServeHTTP(w, req)
			require.Equal(t, 401, w.Code)
		})
	}
	t.Run("uninitialized verifier", func(t *testing.T) {
		r := gin.New()
		r.Use((*GatewayJWTVerifier)(nil).Middleware())
		r.GET("/business", func(c *gin.Context) { t.Fatal("nil verifier allowed request") })
		w := httptest.NewRecorder()
		req := httptest.NewRequest("GET", "/business", nil)
		req.Header.Set(gatewayJWTHeader, valid)
		r.ServeHTTP(w, req)
		require.Equal(t, 401, w.Code)
	})
}

func TestGatewayJWTProductionMiddlewareOrder(t *testing.T) {
	verifier, key := newTestGateway(t)
	checker := &mockIAMChecker{allowed: true}
	r := gin.New()
	registerMiddlewareWithDeps(r, verifier, zap.NewNop(), commmetric.NewPrometheus("gateway_order_test"),
		apiAuthMiddlewareWithDeps(checker, defaultResolver()))
	called := false
	r.POST("/v4/dbs/cluster/delete", func(c *gin.Context) {
		called = true
		api.SuccessResponse(c, nil, "ok")
	})
	for _, valid := range []bool{false, true} {
		called, checker.called = false, false
		req := httptest.NewRequest("POST", "/v4/dbs/cluster/delete", strings.NewReader(`{"bk_username":"user1","clusterName":"c"}`))
		body := &unreadGatewayBody{}
		if valid {
			claims := gatewayTestClaims()
			claims["user"] = map[string]interface{}{"username": "jwt-user", "verified": false}
			req.Header.Set(gatewayJWTHeader, signGatewayToken(t, claims, key, jwt.SigningMethodRS512))
		} else {
			req.Body = body
		}
		w := httptest.NewRecorder()
		r.ServeHTTP(w, req)
		if valid {
			require.Equal(t, 200, w.Code)
		} else {
			require.Equal(t, 401, w.Code)
		}
		require.Equal(t, valid, called)
		require.Equal(t, valid, checker.called)
		if valid {
			require.Equal(t, "user1", checker.username)
		}
		require.False(t, body.read)
	}
	w := httptest.NewRecorder()
	r.ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	require.Equal(t, 200, w.Code)
	require.Contains(t, w.Body.String(), "gateway_order_test")
}

func TestGatewayJWTPublicPaths(t *testing.T) {
	verifier, _ := newTestGateway(t)
	r := gin.New()
	r.RedirectTrailingSlash = false
	r.Use(verifier.Middleware())
	paths := []string{"/metrics", "/v4/dbs/metrics", "/v4/dbs/common/health", "/metrics-extra", "/metrics/child", "/ping", "/v4/dbs/metadata/config"}
	for _, path := range paths {
		r.GET(path, func(c *gin.Context) { c.Status(204) })
		r.POST(path, func(c *gin.Context) { c.Status(204) })
	}
	for i, path := range paths {
		for _, method := range []string{http.MethodGet, http.MethodPost} {
			w := httptest.NewRecorder()
			r.ServeHTTP(w, httptest.NewRequest(method, path, nil))
			expected := 401
			if i < 3 && method == http.MethodGet {
				expected = 204
			}
			require.Equal(t, expected, w.Code, method+" "+path)
		}
	}
}
