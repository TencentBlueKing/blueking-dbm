package api

import (
	"encoding/json"
	"net/http"

	"github.com/gin-gonic/gin"
)

// AuthenticationRequiredResponse 拒绝缺失或无效的网关身份，不暴露验签细节。
func AuthenticationRequiredResponse(c *gin.Context) {
	authenticationResponse(c, http.StatusUnauthorized, "missing or invalid gateway identity")
}

func authenticationResponse(c *gin.Context, status int, message string) {
	resp := &Response{Result: false, Code: ResponseCode(status), Message: message}
	if data, err := json.Marshal(resp); err == nil {
		c.Set("response", string(data))
	}
	c.AbortWithStatusJSON(status, resp)
}
