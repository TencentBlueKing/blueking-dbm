package v2

import (
	"fmt"
	"log/slog"

	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/mysql/db-partition/handler"
	"dbm-services/mysql/db-partition/service"
	servicev2 "dbm-services/mysql/db-partition/service/v2"

	"github.com/gin-gonic/gin"
)

// McpCreateConf MCP 创建分区配置 /partition/v2/mcp_create_conf
// partition_type 由调用方传入，并校验与字段类型一致。
func McpCreateConf(c *gin.Context) {
	var input service.CreatePartitionsInput
	if err := c.ShouldBind(&input); err != nil {
		err = errno.ErrReadEntity.Add(err.Error())
		slog.Error(err.Error())
		handler.SendResponse(c, err, nil)
		return
	}
	partitionType := -1
	if input.PartitionType != nil {
		partitionType = *input.PartitionType
	}
	slog.Info("v2 mcp_create_conf",
		"bk_biz_id", input.BkBizId,
		"db_app_abbr", input.DbAppAbbr,
		"immute_domain", input.ImmuteDomain,
		"creator", input.Creator,
		"partition_type", partitionType)

	err, configs := servicev2.McpCreatePartitionsConfig(&input)
	if err != nil {
		slog.Error(err.Error())
		handler.SendResponse(c, fmt.Errorf("添加分区配置失败!%s", err.Error()), nil)
		return
	}

	resp := struct {
		Items []service.PartitionConfig `json:"items"`
		Info  string                    `json:"info"`
	}{
		Items: configs,
		Info:  "分区配置信息创建成功！",
	}
	handler.SendResponse(c, nil, resp)
}
