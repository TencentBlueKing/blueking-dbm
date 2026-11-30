package api

import (
	"encoding/json"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

func TestAuthenticationRequiredResponse(t *testing.T) {
	gin.SetMode(gin.TestMode)
	r := gin.New()
	var response string
	r.Use(func(c *gin.Context) { c.Next(); response = c.GetString("response") })
	r.Use(AuthenticationRequiredResponse)
	r.GET("/", func(c *gin.Context) { t.Fatal("rejected request reached handler") })
	w := httptest.NewRecorder()
	r.ServeHTTP(w, httptest.NewRequest("GET", "/", nil))
	require.Equal(t, 401, w.Code)
	require.JSONEq(t, w.Body.String(), response)
	var body Response
	require.NoError(t, json.Unmarshal(w.Body.Bytes(), &body))
	require.False(t, body.Result)
	require.Equal(t, ResponseCode(401), body.Code)
	require.Nil(t, body.Data)
	require.Nil(t, body.Error)
}
