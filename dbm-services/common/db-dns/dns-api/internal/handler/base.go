package handler

import (
	"bk-dnsapi/internal/middleware"
	"bk-dnsapi/pkg/errno"
	"bk-dnsapi/pkg/logger"
	"fmt"
	"net/http"

	"github.com/gin-gonic/gin"
)

type Handler struct {
}

// Routes 接口路由
func (h *Handler) Routes() []*gin.RouteInfo {
	return []*gin.RouteInfo{
		{Method: http.MethodPut, Path: "/domain", HandlerFunc: h.AddDns},
		{Method: http.MethodDelete, Path: "/domain", HandlerFunc: h.DelDns},
		{Method: http.MethodPost, Path: "/domain", HandlerFunc: h.UpdateDns},
		{Method: http.MethodPost, Path: "/domain/batch", HandlerFunc: h.UpdateBatchDns},
		{Method: http.MethodPost, Path: "/config", HandlerFunc: h.UpdateConfig},
		{Method: http.MethodPost, Path: "/domain/app", HandlerFunc: h.UpdateDomainApp},
		{Method: http.MethodGet, Path: "/domain", HandlerFunc: h.GetDns},
		{Method: http.MethodGet, Path: "/domain/all", HandlerFunc: h.GetAllDns},
		{Method: http.MethodGet, Path: "/config/all", HandlerFunc: h.GetAllConfig},

		// 域名管理(新功能页面)接口：同步维护域名管理人、更新人、更新时间，原 /domain 接口行为不变
		// 针对非db域名的域名管理页面的接口
		{Method: http.MethodGet, Path: "/domain/nodb", HandlerFunc: h.GetDns},
		{Method: http.MethodPut, Path: "/domain/nodb", HandlerFunc: h.AddDnsV2},
		{Method: http.MethodDelete, Path: "/domain/nodb", HandlerFunc: h.DelDnsV2},
		{Method: http.MethodPost, Path: "/domain/nodb", HandlerFunc: h.UpdateDnsV2},
		{Method: http.MethodGet, Path: "/domain/nodb/search", HandlerFunc: h.SearchDns},
		{Method: http.MethodGet, Path: "/oplog/nodb/domain", HandlerFunc: h.GetDomainOpLog},
		{Method: http.MethodGet, Path: "/oplog/nodb/all", HandlerFunc: h.GetAllOpLog},

		// {Method: http.MethodPost, Path: "/domain/nodb/batch", HandlerFunc: h.UpdateBatchDnsV2},
		// {Method: http.MethodPut, Path: "/oplog/nodb", HandlerFunc: h.AddOpLog},
	}
}

// Response 响应结构体
type Response struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
	Data    Data   `json:"data"`
}

// Data Data结构体
type Data struct {
	Detail  interface{} `json:"detail"`
	RowsNum int64       `json:"rowsNum"`
}

// SendResponse 发送响应
func SendResponse(c *gin.Context, err error, data Data) {
	code, message := errno.DecodeErr(err)
	logger.Info(fmt.Sprintf("send response: {trace_id:%s, code:%d, message:%s, rowsnum:%d}",
		middleware.TraceID(c), code, message, data.RowsNum))
	c.JSON(http.StatusOK, Response{
		Code:    code,
		Message: message,
		Data:    data,
	})
}
