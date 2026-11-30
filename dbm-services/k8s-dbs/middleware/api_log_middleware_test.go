package middleware

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"k8s-dbs/common/api"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
	"github.com/stretchr/testify/require"
	"go.uber.org/zap"
	"go.uber.org/zap/zaptest/observer"
)

func TestRedactedHeaders(t *testing.T) {
	headers := http.Header{
		"x-bkapi-jwt": {"jwt-secret"}, "AUTHORIZATION": {"auth-secret"},
		"X-Bkapi-Authorization": {"app-secret"}, "Cookie": {"cookie-secret"},
		"Proxy-Authorization": {"proxy-secret"}, "Content-Type": {"application/json"},
	}
	before := headers.Clone()
	redacted := redactedHeaders(headers)
	require.Equal(t, before, headers)
	for key := range headers {
		if key == "Content-Type" {
			require.Equal(t, headers[key], redacted[key])
			continue
		}
		require.Equal(t, []string{"[REDACTED]"}, redacted[key])
	}
}

func TestGatewayLogsDoNotLeakCredentials(t *testing.T) {
	verifier, key := newTestGateway(t)
	token := signGatewayToken(t, gatewayTestClaims(), key, jwt.SigningMethodRS512)
	for _, scenario := range []string{"success", "rejected", "panic"} {
		t.Run(scenario, func(t *testing.T) {
			core, observed := observer.New(zap.InfoLevel)
			logger := zap.New(core)
			r := gin.New()
			r.Use(AccessLogMiddleware(logger), SafeRecoveryMiddleware(logger), verifier.Middleware(), LogMiddleware(logger))
			called := false
			r.POST("/business", func(c *gin.Context) {
				called = true
				if scenario == "panic" {
					panic(token)
				}
				api.SuccessResponse(c, nil, "ok")
			})
			req := httptest.NewRequest("POST", "/business", strings.NewReader(`{"value":"safe"}`))
			req.Header.Set(gatewayJWTHeader, token)
			if scenario == "rejected" {
				req.Header.Add(gatewayJWTHeader, "duplicate-secret")
			}
			req.Header.Set("Authorization", "Bearer auth-secret")
			req.Header.Set("X-Bkapi-Authorization", `{"bk_app_secret":"app-secret"}`)
			req.Header.Set("Cookie", "session=cookie-secret")
			before := req.Header.Clone()
			body := &unreadGatewayBody{}
			if scenario == "rejected" {
				req.Body = body
			}
			w := httptest.NewRecorder()
			r.ServeHTTP(w, req)
			expected := map[string]int{"success": 200, "rejected": 401, "panic": 500}[scenario]
			require.Equal(t, expected, w.Code)
			require.Equal(t, scenario != "rejected", called)
			require.False(t, body.read)
			require.Equal(t, before, req.Header)
			require.NotEmpty(t, observed.All())
			var logs strings.Builder
			for _, entry := range observed.All() {
				data, err := json.Marshal(entry.ContextMap())
				require.NoError(t, err)
				logs.Write(data)
				logs.WriteString(entry.Message)
			}
			for _, secret := range []string{token, "auth-secret", "app-secret", "cookie-secret", "duplicate-secret"} {
				require.NotContains(t, logs.String(), secret)
				require.NotContains(t, w.Body.String(), secret)
			}
			if scenario == "success" {
				require.Contains(t, logs.String(), "[REDACTED]")
			}
		})
	}
}
