package v2

import (
	"log/slog"

	"dbm-services/common/go-pubpkg/errno"
	"dbm-services/mysql/db-partition/handler"
	servicev2 "dbm-services/mysql/db-partition/service/v2"

	"github.com/gin-gonic/gin"
)

// MigrateBiz 业务迁移更新分区配置 /partition/v2/migrate_biz
func MigrateBiz(c *gin.Context) {
	var input servicev2.MigrateBizInput
	if err := c.ShouldBind(&input); err != nil {
		err = errno.ErrReadEntity.Add(err.Error())
		slog.Error(err.Error())
		handler.SendResponse(c, err, nil)
		return
	}

	slog.Info("v2 migrate_biz",
		"cluster_type", input.ClusterType,
		"old_bk_biz_id", input.OldBkBizId,
		"immute_domain", input.ImmuteDomain,
		"cluster_id", input.ClusterId,
		"bk_biz_id", input.BkBizId,
		"db_app_abbr", input.DbAppAbbr,
		"bk_biz_name", input.BkBizName)

	info, err := servicev2.MigrateBiz(&input)
	if err != nil {
		slog.Error("v2 migrate_biz failed", "error", err)
		handler.SendResponse(c, err, nil)
		return
	}
	handler.SendResponse(c, nil, info)
}
