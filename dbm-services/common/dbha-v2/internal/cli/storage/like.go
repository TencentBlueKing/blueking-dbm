/**
 * MIT License
 *
 * Copyright (c) 2023 腾讯蓝鲸
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

package storage

import (
	"fmt"
	"strings"

	"dbm-services/common/dbha-v2/pkg/storage/hamodel"

	"gorm.io/gorm"
)

const eventCountExpr = "CAST(CASE WHEN JSON_TYPE(event) = 'ARRAY' THEN JSON_LENGTH(event) ELSE 0 END AS CHAR)"

var likeEscaper = strings.NewReplacer("!", "!!", "%", "!%", "_", "!_")

var (
	machineCountExpr  = castChar("COUNT(DISTINCT machine_id)")
	instanceCountExpr = castChar("COUNT(DISTINCT " + instanceKeyExpr + ")")
	maxReportExpr     = "MAX(report_timestamp)"
	maxReportDecimal  = castChar(maxReportExpr)
	maxReportDisplay  = shanghaiUnixText(maxReportExpr)
	listVersionExpr   = "MAX(" + versionExpr + ")"
	listIPsExpr       = "GROUP_CONCAT(DISTINCT db_ip ORDER BY db_ip SEPARATOR ',')"
)

var statusListLikeExprs = withDatetime("updated_at", []string{
	castChar("bk_cloud_id"), "db_ip", castChar("db_port"), "harvest_type", "db_type_name", "instance_role",
	shanghaiUnixText("report_timestamp"),
})

var statusInstanceLikeExprs = append(append([]string{}, statusListLikeExprs...),
	castChar("report_timestamp"), "agent_id", "access_layer", "cluster_type", "machine_type",
	nullIfJSONText("probe"), nullIfJSONText("event"), eventCountExpr)

var statusRawLikeExprs = []string{nullIfJSONText("host"), nullIfJSONText("data")}

var switchLogLikeExprs = withDatetime(hamodel.DbSwitchingLogFieldCreatedTime, []string{
	castChar(hamodel.DbSwitchingLogFieldID), hamodel.DbSwitchingLogFieldSwitchID,
	castChar(hamodel.DbSwitchingLogFieldBkBizID), castChar(hamodel.DbSwitchingLogFieldBkCloudID),
	hamodel.DbSwitchingLogFieldDbIP, castChar(hamodel.DbSwitchingLogFieldDbPort),
	castChar(hamodel.DbSwitchingLogFieldClusterID), hamodel.DbSwitchingLogFieldClusterName,
	hamodel.DbSwitchingLogFieldDbTypeName, hamodel.DbSwitchingLogFieldLevel,
	hamodel.DbSwitchingLogFieldActionScope, hamodel.DbSwitchingLogFieldContent,
})

var aggregateLikeExprs = []string{
	"version", machineCountExpr, instanceCountExpr, maxReportDecimal, maxReportDisplay,
}

var listLikeExprs = []string{
	listCloudIDsExpr, listProbeIPsExpr, listVersionExpr, listDbTypesExpr, instanceCountExpr,
	listIPsExpr, listUptimeExpr, maxReportDecimal, maxReportDisplay,
}

var (
	whereLikeExprs      = exprSet(statusInstanceLikeExprs, statusRawLikeExprs, switchLogLikeExprs)
	aggregateHavingLike = exprSet(aggregateLikeExprs)
	listHavingLike      = exprSet(listLikeExprs)
)

func castChar(expr string) string {
	return "CAST(" + expr + " AS CHAR)"
}

func shanghaiUnixText(sec string) string {
	return "CASE WHEN " + sec + " > 0 THEN DATE_FORMAT(DATE_ADD('1970-01-01 08:00:00', INTERVAL " + sec +
		" SECOND), '%Y-%m-%dT%H:%i:%s+08:00') ELSE '' END"
}

func datetimeTexts(col string) []string {
	return []string{castChar(col), "DATE_FORMAT(" + col + ", '%Y-%m-%dT%H:%i:%s')"}
}

func withDatetime(col string, exprs []string) []string {
	return append(append([]string{}, exprs...), datetimeTexts(col)...)
}

func nullIfJSONText(col string) string {
	return "NULLIF(" + castChar(col) + ", 'null')"
}

func exprSet(groups ...[]string) map[string]struct{} {
	set := make(map[string]struct{})
	for _, group := range groups {
		for _, expr := range group {
			set[expr] = struct{}{}
		}
	}

	return set
}

func applyLike(q *gorm.DB, pattern string, exprs ...string) *gorm.DB {
	return applyLikeClause(q, whereLikeExprs, pattern, exprs, false)
}

func applyLikeHaving(q *gorm.DB, allowed map[string]struct{}, pattern string, exprs ...string) *gorm.DB {
	return applyLikeClause(q, allowed, pattern, exprs, true)
}

func applyLikeClause(q *gorm.DB, allowed map[string]struct{}, pattern string, exprs []string, having bool) *gorm.DB {
	if pattern == "" || len(exprs) == 0 {
		return q
	}

	for _, expr := range exprs {
		if _, ok := allowed[expr]; !ok {
			_ = q.AddError(fmt.Errorf("unsupported like expression"))
			return q
		}
	}

	escaped := "%" + likeEscaper.Replace(strings.ToLower(pattern)) + "%"
	parts := make([]string, len(exprs))
	args := make([]any, len(exprs))
	for i, expr := range exprs {
		parts[i] = "LOWER(" + expr + ") LIKE ? ESCAPE '!'"
		args[i] = escaped
	}

	sql := "(" + strings.Join(parts, " OR ") + ")"
	if having {
		return q.Having(sql, args...)
	}

	return q.Where(sql, args...)
}
