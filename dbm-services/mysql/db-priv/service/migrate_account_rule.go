package service

import (
	"dbm-services/common/go-pubpkg/errno"
	"fmt"
	"time"

	"github.com/jinzhu/gorm"
)

const migratorName = "migrator"

// MigrateAccountRuleInDbm DBM一个业务下的集群拆分到另一个业务，账号规则也需要迁移
func (m *MigrateInDbmPara) MigrateAccountRuleInDbm(jsonPara string, ticket string) ([]string, []string, error) {
	AddPrivLog(PrivLog{BkBizId: m.TargetBiz, Ticket: ticket, Operator: "dbm_clone", Para: jsonPara, Time: time.Now()})

	dbType, err := m.migrateDbType()
	if err != nil {
		return nil, nil, err
	}
	if err := m.validateBiz(); err != nil {
		return nil, nil, err
	}

	sourceAccounts, err := m.querySourceAccounts(dbType)
	if err != nil {
		return nil, nil, err
	}
	if len(sourceAccounts) == 0 {
		return nil, nil, fmt.Errorf("no user to be cloned")
	}
	migrateUsers := make([]string, 0, len(sourceAccounts))
	for _, v := range sourceAccounts {
		migrateUsers = append(migrateUsers, v.User)
	}

	conflictUsers, err := m.findConflictUsers(dbType, migrateUsers)
	if err != nil {
		return nil, nil, err
	}
	if len(conflictUsers) > 0 {
		return conflictUsers, nil, fmt.Errorf("some users already exist in target biz:%d", m.TargetBiz)
	}

	sourceRules, err := m.querySourceRules(dbType, sourceAccounts)
	if err != nil {
		return nil, nil, err
	}

	err = DB.Self.Transaction(func(tx *gorm.DB) error {
		return m.migrateInTransaction(tx, dbType, sourceAccounts, sourceRules)
	})
	if err != nil {
		return nil, nil, err
	}
	return nil, migrateUsers, nil
}

// migrateDbType 将集群类型转换为账号表记录的 cluster_type
func (m *MigrateInDbmPara) migrateDbType() (string, error) {
	if m.ClusterType == nil {
		return "", errno.ClusterTypeIsEmpty
	}
	switch *m.ClusterType {
	case tendbha, tendbsingle:
		return mysql, nil
	case tendbcluster:
		return tendbcluster, nil
	default:
		return "", errno.NotSupportedClusterType
	}
}

func (m *MigrateInDbmPara) validateBiz() error {
	if m.SourceBiz == 0 || m.TargetBiz == 0 {
		return errno.BkBizIdIsEmpty
	}
	if m.SourceBiz == m.TargetBiz {
		return fmt.Errorf("source biz and target biz are the same: %d", m.SourceBiz)
	}
	return nil
}

// querySourceAccounts 查询有哪些账号需要迁移
func (m *MigrateInDbmPara) querySourceAccounts(dbType string) ([]*TbAccounts, error) {
	var sourceAccounts []*TbAccounts
	query := DB.Self.Model(&TbAccounts{}).
		Where("bk_biz_id = ? AND cluster_type = ?", m.SourceBiz, dbType)
	if len(m.Users) > 0 {
		query = query.Where("user IN (?)", m.Users)
	}
	if err := query.Order("id").Scan(&sourceAccounts).Error; err != nil {
		return nil, err
	}
	return sourceAccounts, nil
}

// findConflictUsers 检查目标业务下待迁移账号是否已经存在
func (m *MigrateInDbmPara) findConflictUsers(dbType string, users []string) ([]string, error) {
	var targetAccounts []*TbAccounts
	err := DB.Self.Model(&TbAccounts{}).
		Where("bk_biz_id = ? AND cluster_type = ? AND user IN (?)", m.TargetBiz, dbType, users).
		Scan(&targetAccounts).Error
	if err != nil {
		return nil, err
	}
	conflictUsers := make([]string, 0, len(targetAccounts))
	for _, v := range targetAccounts {
		conflictUsers = append(conflictUsers, v.User)
	}
	return conflictUsers, nil
}

// querySourceRules 查询需要迁移的账号规则
func (m *MigrateInDbmPara) querySourceRules(dbType string, sourceAccounts []*TbAccounts) ([]*TbAccountRules, error) {
	accountIds := make([]int64, 0, len(sourceAccounts))
	for _, v := range sourceAccounts {
		accountIds = append(accountIds, v.Id)
	}
	var sourceRules []*TbAccountRules
	err := DB.Self.Model(&TbAccountRules{}).
		Where("bk_biz_id = ? AND cluster_type = ? AND account_id IN (?)", m.SourceBiz, dbType, accountIds).
		Order("id").Scan(&sourceRules).Error
	if err != nil {
		return nil, err
	}
	return sourceRules, nil
}

// migrateInTransaction 在同一事务内迁移账号与账号规则，任一步失败则整体回滚
func (m *MigrateInDbmPara) migrateInTransaction(
	tx *gorm.DB, dbType string, sourceAccounts []*TbAccounts, sourceRules []*TbAccountRules,
) error {
	vtime := time.Now()
	if err := m.createMigratedAccounts(tx, sourceAccounts, vtime); err != nil {
		return err
	}
	if len(sourceRules) == 0 {
		return nil
	}
	oldToNewId, err := m.queryMigratedAccountIdMap(tx, dbType, sourceAccounts)
	if err != nil {
		return err
	}
	return m.createMigratedRules(tx, sourceRules, oldToNewId, vtime)
}

func (m *MigrateInDbmPara) createMigratedAccounts(tx *gorm.DB, sourceAccounts []*TbAccounts, vtime time.Time) error {
	newAccounts := make([]TbAccounts, 0, len(sourceAccounts))
	for _, v := range sourceAccounts {
		newAccounts = append(newAccounts, TbAccounts{
			BkBizId:     m.TargetBiz,
			ClusterType: v.ClusterType,
			User:        v.User,
			Psw:         v.Psw,
			Creator:     migratorName,
			CreateTime:  vtime,
			Operator:    migratorName,
			UpdateTime:  vtime,
			Sid:         v.Sid,
		})
	}
	for i := range newAccounts {
		if err := tx.Create(&newAccounts[i]).Error; err != nil {
			return fmt.Errorf("create target account %s: %w", newAccounts[i].User, err)
		}
	}
	return nil
}

// queryMigratedAccountIdMap 回查目标业务下新插入账号的主键，返回 旧账号id -> 新账号id 的映射
func (m *MigrateInDbmPara) queryMigratedAccountIdMap(
	tx *gorm.DB, dbType string, sourceAccounts []*TbAccounts,
) (map[int64]int64, error) {
	users := make([]string, 0, len(sourceAccounts))
	idToUser := make(map[int64]string, len(sourceAccounts))
	for _, v := range sourceAccounts {
		users = append(users, v.User)
		idToUser[v.Id] = v.User
	}
	var insertedAccounts []*TbAccounts
	err := tx.Model(&TbAccounts{}).
		Where("bk_biz_id = ? AND cluster_type = ? AND user IN (?)", m.TargetBiz, dbType, users).
		Scan(&insertedAccounts).Error
	if err != nil {
		return nil, fmt.Errorf("query inserted accounts: %w", err)
	}
	userToNewId := make(map[string]int64, len(insertedAccounts))
	for _, v := range insertedAccounts {
		userToNewId[v.User] = v.Id
	}
	oldToNewId := make(map[int64]int64, len(sourceAccounts))
	for oldId, user := range idToUser {
		newId, ok := userToNewId[user]
		if !ok {
			return nil, fmt.Errorf("new account not found for user %s", user)
		}
		oldToNewId[oldId] = newId
	}
	return oldToNewId, nil
}

func (m *MigrateInDbmPara) createMigratedRules(
	tx *gorm.DB, sourceRules []*TbAccountRules, oldToNewId map[int64]int64, vtime time.Time,
) error {
	newRules := make([]TbAccountRules, 0, len(sourceRules))
	for _, v := range sourceRules {
		newAccountId, ok := oldToNewId[v.AccountId]
		if !ok {
			return fmt.Errorf("new account not found for rule id %d, account_id %d", v.Id, v.AccountId)
		}
		newRules = append(newRules, TbAccountRules{
			BkBizId:     m.TargetBiz,
			ClusterType: v.ClusterType,
			AccountId:   newAccountId,
			Dbname:      v.Dbname,
			Priv:        v.Priv,
			DmlDdlPriv:  v.DmlDdlPriv,
			GlobalPriv:  v.GlobalPriv,
			Creator:     migratorName,
			CreateTime:  vtime,
			Operator:    migratorName,
			UpdateTime:  vtime,
		})
	}
	for i := range newRules {
		if err := tx.Create(&newRules[i]).Error; err != nil {
			return fmt.Errorf("create target account rule for dbname %s: %w", newRules[i].Dbname, err)
		}
	}
	return nil
}
