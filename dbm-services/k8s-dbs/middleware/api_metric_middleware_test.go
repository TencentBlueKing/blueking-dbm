package middleware

import (
	"io"
	"net/http/httptest"
	"strings"
	"testing"

	dbsmetrics "k8s-dbs/metric"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

func TestAPISourceTagsUseGatewayAppAndBodyUsername(t *testing.T) {
	gin.SetMode(gin.TestMode)
	cases := []struct {
		name     string
		body     string
		identity GatewayIdentity
		username string
	}{
		{"body user", `{"bk_username":"body-user","bk_app_code":"forged-app"}`, GatewayIdentity{AppCode: "trusted-app"}, "body-user"},
		{"missing body", "", GatewayIdentity{AppCode: "trusted-app"}, ""},
		{"missing username", `{}`, GatewayIdentity{AppCode: "trusted-app"}, ""},
		{"invalid username", `{"bk_username":123}`, GatewayIdentity{AppCode: "trusted-app"}, ""},
		{"duplicate username", `{"bk_username":"first","bk_username":"second"}`, GatewayIdentity{AppCode: "trusted-app"}, ""},
		{"no authenticated app", `{"bk_username":"body-user"}`, GatewayIdentity{}, ""},
	}
	for _, method := range []string{"GET", "POST"} {
		for _, tc := range cases {
			t.Run(method+"/"+tc.name, func(t *testing.T) {
				c, _ := gin.CreateTestContext(httptest.NewRecorder())
				c.Request = httptest.NewRequest(method, "/business?bk_username=query-user&bk_app_code=query-app", strings.NewReader(tc.body))
				c.Set(gatewayIdentityKey, tc.identity)
				tags := dbsmetrics.BaseMetricTags{}
				setAPISourceTags(c, &tags)
				require.Equal(t, tc.username, tags.BkUserName)
				require.Equal(t, tc.identity.AppCode, tags.BkAppCode)
				remaining, err := io.ReadAll(c.Request.Body)
				require.NoError(t, err)
				require.Equal(t, tc.body, string(remaining))
			})
		}
	}
}

func TestPublicMetricsSkipBusinessParsing(t *testing.T) {
	gin.SetMode(gin.TestMode)
	r := gin.New()
	r.Use(APIMetricsMiddleware())
	for _, path := range []string{"/metrics", "/v4/dbs/metrics", "/v4/dbs/common/health"} {
		r.GET(path, func(c *gin.Context) { c.String(200, "plain text") })
		w := httptest.NewRecorder()
		req := httptest.NewRequest("GET", path, nil)
		body := &unreadGatewayBody{}
		req.Body = body
		r.ServeHTTP(w, req)
		require.Equal(t, 200, w.Code)
		require.Equal(t, "plain text", w.Body.String())
		require.False(t, body.read)
	}
}
