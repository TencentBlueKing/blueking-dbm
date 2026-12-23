package restore

import (
	"fmt"
	"regexp"
	"strings"

	"github.com/samber/lo"

	"dbm-services/mysql/db-tools/dbactuator/pkg/native"
)

// tableObjectFilter 全备的库表级过滤条件，来自 index 文件的 backup_filter。
// gomysqlbinlog 支持完整的 --databases/--exclude-databases/--tables/--exclude-tables，
// 所以这里不需要像 mysqlbinlog 那样用 database_list 去展开 exclude
type tableObjectFilter struct {
	// Databases 备份指定的库，为空 或者 ["*"] 表示全部库
	Databases []string `json:"databases"`
	// ExcludeDatabases 备份排除的库
	ExcludeDatabases []string `json:"exclude_databases"`
	// Tables 备份指定的表，为空 或者 ["*"] 表示全部表
	Tables []string `json:"tables"`
	// ExcludeTables 备份排除的表
	ExcludeTables []string `json:"exclude_tables"`
}

// isEmpty 没有任何有效的过滤条件，即全库全表备份
func (f *tableObjectFilter) isEmpty() bool {
	isAllInclude := isMatchAllObjects(f.Databases) && isMatchAllObjects(f.Tables)
	// database exclude 只包含 sys db 的话，认为没有过滤
	isAllSysdbExclude := lo.Every(native.DBSys, f.ExcludeDatabases)
	return isAllInclude && isAllSysdbExclude && len(f.ExcludeTables) == 0
}

// isMatchAllObjects 没有指定，或者指定为 * 都表示匹配全部
func isMatchAllObjects(objects []string) bool {
	return len(objects) == 0 || (len(objects) == 1 && objects[0] == "*")
}

// mergeIncludeFilter 合并两边的正向过滤条件(databases 或者 tables)，取交集。
// 任意一边为空或者 ["*"] 表示全部，此时取另一边的条件。
// gomysqlbinlog 的模式匹配只支持 % 和单独的 *，没法表达两个模式的 AND，
// 所以交集按覆盖关系计算：保留被对方模式覆盖的那个更具体的条件
func mergeIncludeFilter(name string, callerObjects, backupObjects []string) ([]string, error) {
	if isMatchAllObjects(backupObjects) {
		return callerObjects, nil
	}
	if isMatchAllObjects(callerObjects) {
		return backupObjects, nil
	}
	var merged []string
	// 调用方的条件被备份条件覆盖(调用方更具体，或者完全相同)
	for _, item := range callerObjects {
		if objectCoveredBy(backupObjects, item) {
			merged = append(merged, item)
		}
	}
	// 备份的条件被调用方条件覆盖(备份更具体)
	for _, item := range backupObjects {
		if objectCoveredBy(callerObjects, item) && !objectCoveredBy(merged, item) {
			merged = append(merged, item)
		}
	}
	merged = lo.Uniq(merged)
	if len(merged) == 0 {
		return nil, fmt.Errorf(
			"%s filter conflict: binlog_opt=%v has no overlap with backup index %s=%v, "+
				"please specify exact %s names contained in the backup",
			name, callerObjects, name, backupObjects, name)
	}
	return merged, nil
}

// objectCoveredBy item 是否被 patterns 里的某个模式覆盖。覆盖是指两者指向同一批对象，
// 或者 patterns 里的模式范围更大(比如 db% 覆盖 db1)。* 单独使用表示覆盖全部。
// patterns 为空时不覆盖任何对象
func objectCoveredBy(patterns []string, item string) bool {
	if len(patterns) == 1 && patterns[0] == "*" {
		return true
	}
	for _, pattern := range patterns {
		if pattern == item || patternMatchObject(pattern, item) {
			return true
		}
	}
	return false
}

// patternMatchObject gomysqlbinlog 的库表模式匹配：% 和 * 匹配任意字符，其它字符按字面量匹配
func patternMatchObject(pattern, object string) bool {
	var sb strings.Builder
	sb.WriteString("^")
	for _, c := range pattern {
		switch c {
		case '%', '*':
			sb.WriteString(".*")
		default:
			sb.WriteString(regexp.QuoteMeta(string(c)))
		}
	}
	sb.WriteString("$")
	matched, err := regexp.MatchString(sb.String(), object)
	if err != nil {
		//logger.Warn("invalid object pattern %s: %s", pattern, err.Error())
		return false
	}
	return matched
}
