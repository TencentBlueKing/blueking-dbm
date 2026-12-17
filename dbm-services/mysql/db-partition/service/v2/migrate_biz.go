package v2

import (
	"errors"
	"strings"

	"dbm-services/mysql/db-partition/model"

	"golang.org/x/exp/slog"
	"gorm.io/gorm"
)

// MigrateBizInput POST /partition/v2/migrate_biz 入参
// 用旧业务、域名、集群定位配置，把业务三字段改成新业务。
type MigrateBizInput struct {
	ClusterType  string `json:"cluster_type" binding:"required"`
	OldBkBizId   int64  `json:"old_bk_biz_id" binding:"required"`
	ImmuteDomain string `json:"immute_domain" binding:"required"`
	ClusterId    int    `json:"cluster_id" binding:"required"`
	BkBizId      int64  `json:"bk_biz_id" binding:"required"`
	DbAppAbbr    string `json:"db_app_abbr" binding:"required"`
	BkBizName    string `json:"bk_biz_name" binding:"required"`
}

// MigrateBiz 业务迁移时更新该集群下全部分区配置的业务字段。
// 先确认有配置，再用一条 UPDATE 改完；失败回滚事务。
func MigrateBiz(input *MigrateBizInput) (string, error) {
	normalizeMigrateBizInput(input)

	tbName, _, err := resolvePartitionTablesV2(input.ClusterType)
	if err != nil {
		return "", err
	}

	tx := model.DB.Self.Begin()
	if tx.Error != nil {
		return "", tx.Error
	}
	committed := false
	defer func() {
		if !committed {
			tx.Rollback()
		}
	}()

	var probe struct {
		ID int `gorm:"column:id"`
	}
	err = tx.Table(tbName).
		Select("id").
		Where("bk_biz_id = ? and immute_domain = ? and cluster_id = ?",
			input.OldBkBizId, input.ImmuteDomain, input.ClusterId).
		Take(&probe).Error
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return "该集群无分区配置，无需迁移。", nil
	}
	if err != nil {
		slog.Error("v2 migrate_biz query config failed", "error", err)
		return "", err
	}

	result := tx.Table(tbName).
		Where("bk_biz_id = ? and immute_domain = ? and cluster_id = ?",
			input.OldBkBizId, input.ImmuteDomain, input.ClusterId).
		Updates(map[string]interface{}{
			"bk_biz_id":   input.BkBizId,
			"db_app_abbr": input.DbAppAbbr,
			"bk_biz_name": input.BkBizName,
		})
	if result.Error != nil {
		slog.Error("v2 migrate_biz update failed",
			"table", tbName,
			"old_bk_biz_id", input.OldBkBizId,
			"bk_biz_id", input.BkBizId,
			"immute_domain", input.ImmuteDomain,
			"cluster_id", input.ClusterId,
			"error", result.Error)
		return "", result.Error
	}

	if err = tx.Commit().Error; err != nil {
		slog.Error("v2 migrate_biz commit failed", "error", err)
		return "", err
	}
	committed = true

	slog.Info("v2 migrate_biz done",
		"table", tbName,
		"old_bk_biz_id", input.OldBkBizId,
		"bk_biz_id", input.BkBizId,
		"immute_domain", input.ImmuteDomain,
		"cluster_id", input.ClusterId,
		"updated_count", result.RowsAffected)
	return "业务迁移更新分区配置成功！", nil
}

func normalizeMigrateBizInput(input *MigrateBizInput) {
	input.ClusterType = strings.TrimSpace(input.ClusterType)
	input.ImmuteDomain = strings.TrimSpace(input.ImmuteDomain)
	input.DbAppAbbr = strings.TrimSpace(input.DbAppAbbr)
	input.BkBizName = strings.TrimSpace(input.BkBizName)
}
