package v2

import (
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"dbm-services/mysql/db-partition/model"
	"dbm-services/mysql/db-partition/service"
)

// mcpPartitionColumnTypes MCP 写入允许的分区类型，以及每种类型允许的字段类型。
// 仅 MCP 创建使用，不参与已有 create_conf 的类型推断。
var mcpPartitionColumnTypes = map[int][]string{
	0:   {"date", "datetime"},
	5:   {"timestamp"},
	6:   {"int", "bigint"},
	7:   {"date", "datetime"},
	8:   {"timestamp"},
	101: {"int", "bigint"},
}

// McpCreatePartitionsConfig MCP 创建分区配置。partition_type 必须由调用方传入。
func McpCreatePartitionsConfig(input *service.CreatePartitionsInput) (error, []service.PartitionConfig) {
	tbName, logTbName, err := mcpResolvePartitionTables(input.ClusterType)
	if err != nil {
		return err, nil
	}
	if err := mcpValidateCreateInput(input); err != nil {
		return err, nil
	}
	partitionType, err := mcpValidatePartitionType(input)
	if err != nil {
		return err, nil
	}

	warnings, err := mcpGatherCreateWarnings(input, tbName)
	if err != nil {
		return err, nil
	}
	if len(warnings) > 0 {
		return errors.New(strings.Join(warnings, "\n")), nil
	}

	reservedPartition := input.ExpireTime / input.PartitionTimeInterval
	configs, err := mcpInsertPartitionConfigs(input, tbName, logTbName, reservedPartition, partitionType)
	if err != nil {
		return err, nil
	}
	return nil, configs
}

func mcpResolvePartitionTables(clusterType string) (tbName, logTbName string, err error) {
	switch strings.ToLower(clusterType) {
	case service.Tendbha, service.Tendbsingle:
		return service.MysqlPartitionConfigV2, service.MysqlManageLogsTable, nil
	case service.Tendbcluster:
		return service.SpiderPartitionConfigV2, service.SpiderManageLogsTable, nil
	default:
		return "", "", errors.New("不支持的db类型")
	}
}

func mcpValidateCreateInput(input *service.CreatePartitionsInput) error {
	if len(input.PartitionColumn) == 0 {
		return errors.New("请输入分区字段！")
	}
	if len(input.DbLikes) == 0 || len(input.TbLikes) == 0 {
		return errors.New("库表名不能为空！")
	}
	if input.PartitionTimeInterval < 1 {
		return errors.New("分区间隔不能小于1")
	}
	if input.ExpireTime < input.PartitionTimeInterval {
		return errors.New("过期时间必须不小于分区间隔")
	}
	if input.ExpireTime%input.PartitionTimeInterval != 0 {
		return errors.New("过期时间必须是分区间隔的整数倍")
	}
	return nil
}

func mcpValidatePartitionType(input *service.CreatePartitionsInput) (int, error) {
	if input.PartitionType == nil {
		return 0, errors.New("请传入分区类型 partition_type")
	}
	partitionType := *input.PartitionType
	allowed, ok := mcpPartitionColumnTypes[partitionType]
	if !ok {
		return 0, fmt.Errorf("不支持的分区类型 %d，仅支持 0、5、6、7、8、101", partitionType)
	}
	columnType := strings.ToLower(strings.TrimSpace(input.PartitionColumnType))
	for _, typ := range allowed {
		if columnType == typ {
			return partitionType, nil
		}
	}
	return 0, fmt.Errorf("分区类型 %d 与字段类型 %s 不匹配，允许的字段类型：%s",
		partitionType, input.PartitionColumnType, strings.Join(allowed, "、"))
}

func mcpGatherCreateWarnings(input *service.CreatePartitionsInput, tbName string) ([]string, error) {
	warnings1, err := mcpCompareWithSameArray(input)
	if err != nil {
		return nil, err
	}
	warnings2, err := mcpCompareWithExistDB(input, tbName)
	if err != nil {
		return nil, err
	}
	return append(warnings1, warnings2...), nil
}

func mcpInsertPartitionConfigs(
	input *service.CreatePartitionsInput,
	tbName, logTbName string,
	reservedPartition, partitionType int,
) ([]service.PartitionConfig, error) {
	var (
		configs []service.PartitionConfig
		errs    []string
	)

	base := service.PartitionConfig{
		BkBizId:               input.BkBizId,
		DbAppAbbr:             input.DbAppAbbr,
		BkBizName:             input.BkBizName,
		ImmuteDomain:          input.ImmuteDomain,
		Port:                  input.Port,
		BkCloudId:             input.BkCloudId,
		ClusterId:             input.ClusterId,
		PartitionColumn:       input.PartitionColumn,
		PartitionColumnType:   input.PartitionColumnType,
		ReservedPartition:     reservedPartition,
		ExtraPartition:        extraPartitionDefault,
		PartitionTimeInterval: input.PartitionTimeInterval,
		PartitionType:         partitionType,
		ExpireTime:            input.ExpireTime,
		TimeZone:              input.TimeZone,
		Creator:               input.Creator,
		Updator:               input.Updator,
		Phase:                 phaseOnline,
		CreateTime:            time.Now(),
		UpdateTime:            time.Now(),
	}

	for _, dblike := range input.DbLikes {
		for _, tblike := range input.TbLikes {
			cfg := base
			cfg.DbLike = dblike
			cfg.TbLike = tblike

			if err := model.DB.Self.Table(tbName).Create(&cfg).Error; err != nil {
				errs = append(errs, fmt.Sprintf("dblike=%s tblike=%s err=%s", dblike, tblike, err.Error()))
				continue
			}

			configs = append(configs, cfg)
			service.CreateManageLog(tbName, logTbName, cfg.ID, opInsert, input.Creator)
		}
	}

	if len(errs) > 0 {
		return nil, fmt.Errorf("errors: %s", strings.Join(errs, "\n"))
	}
	return configs, nil
}

func mcpCompareWithSameArray(m *service.CreatePartitionsInput) (warnings []string, err error) {
	l := len(m.DbLikes)
	for i := 0; i < l; i++ {
		dbi := m.DbLikes[i]
		for j := i + 1; j < l; j++ {
			dbj := m.DbLikes[j]
			dbiReg, err := regexp.Compile(strings.Replace(dbi+"$", "%", ".*", -1))
			if err != nil {
				return warnings, err
			}
			dbjReg, err := regexp.Compile(strings.Replace(dbj+"$", "%", ".*", -1))
			if err != nil {
				return warnings, err
			}
			if dbiReg.MatchString(dbj) || dbjReg.MatchString(dbi) {
				warning := fmt.Sprintf("本次提交中，规则%s与规则%s存在冲突，请修改后再次提交！", dbi, dbj)
				warnings = append(warnings, warning)
			}
		}
	}
	return warnings, nil
}

func mcpCompareWithExistDB(m *service.CreatePartitionsInput, tbName string) (warnings []string, err error) {
	existRules, err := mcpCheckExistRules(m, tbName)
	if err != nil {
		return warnings, err
	}

	for _, db := range m.DbLikes {
		for _, existRule := range existRules {
			dbReg, err := regexp.Compile(strings.Replace(db+"$", "%", ".*", -1))
			if err != nil {
				return warnings, err
			}
			dbExistReg, err := regexp.Compile(strings.Replace(existRule.DbLike+"$", "%", ".*", -1))
			if err != nil {
				return warnings, err
			}
			if dbReg.MatchString(existRule.DbLike) || dbExistReg.MatchString(db) {
				for _, tb := range m.TbLikes {
					if tb == existRule.TbLike {
						warning := fmt.Sprintf("本次提交中，规则%s.%s与已有规则%s.%s存在冲突，请修改后再次提交！",
							db, tb, existRule.DbLike, existRule.TbLike)
						warnings = append(warnings, warning)
					}
				}
			}
		}
	}
	return warnings, nil
}

func mcpCheckExistRules(m *service.CreatePartitionsInput, tbName string) (existRules []service.ExistRule, err error) {
	err = model.DB.Self.Table(tbName).Select("dblike", "tblike").
		Where("bk_biz_id = ? and immute_domain = ? and bk_cloud_id = ?", m.BkBizId, m.ImmuteDomain, m.BkCloudId).
		Find(&existRules).Error
	if err != nil {
		return existRules, err
	}
	return existRules, nil
}
