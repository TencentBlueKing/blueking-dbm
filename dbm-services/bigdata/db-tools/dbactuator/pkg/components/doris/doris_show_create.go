package doris

import (
	"database/sql"
	"fmt"
	"regexp"
	"strings"

	"dbm-services/bigdata/db-tools/dbactuator/pkg/util/dorisutil"
)

// maxShowCreateTables 限制单次查询的表数量，与 MCP 入参 MAX_TABLE_COUNT 一致。
const maxShowCreateTables = 20

// partitionDefinitionPattern 统计分区列表中的 PARTITION 定义个数。
var partitionDefinitionPattern = regexp.MustCompile(`(?i)\bPARTITION\s+`)

// partitionByPattern 定位建表语句中的 PARTITION BY 子句，不区分大小写。
var partitionByPattern = regexp.MustCompile(`(?i)\bPARTITION\s+BY\b`)

// showCreateTablesResult 是批量建表语句的返回。单表失败记在该项的 error 上。
type showCreateTablesResult struct {
	Tables []showCreateTableResult `json:"tables"`
}

// showCreateTableResult 是一张表的建表语句。分区列表过长时只保留数量和首尾范围。
type showCreateTableResult struct {
	DBName           string `json:"db_name"`
	TableName        string `json:"table_name"`
	CreateTable      string `json:"create_table,omitempty"`
	PartitionCount   int    `json:"partition_count,omitempty"`
	PartitionRange   string `json:"partition_range,omitempty"`
	PartitionClipped bool   `json:"partition_clipped"`
	Error            string `json:"error,omitempty"`
}

// queryShowCreateTables 逐张表执行 SHOW CREATE TABLE。重复的库表只查一次。
func queryShowCreateTables(db *sql.DB, params *SlowQueryParams) (*showCreateTablesResult, error) {
	if len(params.Tables) == 0 {
		return nil, fmt.Errorf("tables cannot be empty")
	}
	if len(params.Tables) > maxShowCreateTables {
		return nil, fmt.Errorf("at most %d tables can be queried at once", maxShowCreateTables)
	}

	result := &showCreateTablesResult{Tables: make([]showCreateTableResult, 0, len(params.Tables))}
	seen := make(map[string]struct{})
	for _, table := range params.Tables {
		if !dorisutil.SafeIdentifier(table.DBName) || !dorisutil.SafeIdentifier(table.TableName) {
			result.Tables = append(result.Tables, showCreateTableResult{
				DBName: table.DBName, TableName: table.TableName,
				Error: "database and table names may contain only letters, digits, and underscores",
			})
			continue
		}
		key := table.DBName + "\x00" + table.TableName
		if _, ok := seen[key]; ok {
			continue
		}
		seen[key] = struct{}{}

		query := fmt.Sprintf("SHOW CREATE TABLE %s", dorisutil.QuoteQualifiedIdentifier(table.DBName+"."+table.TableName))
		rows, err := dorisutil.QueryRows(db, query)
		if err != nil {
			result.Tables = append(result.Tables, showCreateTableResult{
				DBName: table.DBName, TableName: table.TableName, Error: err.Error(),
			})
			continue
		}
		// 表不存在时 QueryRows 已经返回错误。这里兜住结果为空或缺少建表语句列的异常返回，
		// 避免 rows[0] 越界或返回一个没有 error 的空 create_table。
		if len(rows) == 0 {
			result.Tables = append(result.Tables, showCreateTableResult{
				DBName: table.DBName, TableName: table.TableName, Error: "show create table returned no rows",
			})
			continue
		}
		createSQL, ok := createStatement(rows[0])
		if !ok || createSQL == "" {
			result.Tables = append(result.Tables, showCreateTableResult{
				DBName: table.DBName, TableName: table.TableName, Error: "show create table returned no create statement",
			})
			continue
		}
		clipped, partitionCount, partitionRange, partitionClipped := clipPartitionDefinitions(createSQL)
		result.Tables = append(result.Tables, showCreateTableResult{
			DBName: table.DBName, TableName: table.TableName, CreateTable: clipped,
			PartitionCount: partitionCount, PartitionRange: partitionRange,
			PartitionClipped: partitionClipped,
		})
	}
	return result, nil
}

// createStatement 从 SHOW CREATE 的结果行里取出建表或建视图语句。
func createStatement(row map[string]interface{}) (string, bool) {
	if statement, ok := dorisutil.RowString(row, "Create Table"); ok && statement != "" {
		return statement, true
	}
	return dorisutil.RowString(row, "Create View")
}

// clipPartitionDefinitions 去掉分区定义列表，保留分区数量和首尾范围，避免 DDL 过长。
func clipPartitionDefinitions(createSQL string) (string, int, string, bool) {
	// 直接在原串上不区分大小写地查找。先转大写再取下标，遇到转大写后字节长度会变的字符时下标会错位。
	partitionByLoc := partitionByPattern.FindStringIndex(createSQL)
	if partitionByLoc == nil {
		return createSQL, 0, "", false
	}
	partitionBy := partitionByLoc[0]
	keyStart := strings.Index(createSQL[partitionBy:], "(")
	if keyStart < 0 {
		return createSQL, 0, "", false
	}
	keyStart += partitionBy
	keyEnd := matchingParen(createSQL, keyStart)
	if keyEnd < 0 {
		return createSQL, 0, "", false
	}
	listStart := keyEnd + 1
	for listStart < len(createSQL) && (createSQL[listStart] == ' ' || createSQL[listStart] == '\n' || createSQL[listStart] == '\r' || createSQL[listStart] == '\t') {
		listStart++
	}
	if listStart >= len(createSQL) || createSQL[listStart] != '(' {
		return createSQL, 0, "", false
	}
	listEnd := matchingParen(createSQL, listStart)
	if listEnd < 0 {
		return createSQL, 0, "", false
	}
	body := createSQL[listStart+1 : listEnd]
	count := len(partitionDefinitionPattern.FindAllStringIndex(body, -1))
	if count == 0 {
		return createSQL, 0, "", false
	}
	rangeSummary := summarizePartitionRange(body)
	replacement := fmt.Sprintf("(\n  /* %d partition definitions omitted */\n)", count)
	return createSQL[:listStart] + replacement + createSQL[listEnd+1:], count, rangeSummary, true
}

// matchingParen 找到与 start 处括号配对的位置。字符串和反引号内的括号不计数。
func matchingParen(value string, start int) int {
	depth := 0
	inSingle, inDouble, inBacktick := false, false, false
	for i := start; i < len(value); i++ {
		switch value[i] {
		case '\'':
			if !inDouble && !inBacktick && (i == 0 || value[i-1] != '\\') {
				inSingle = !inSingle
			}
		case '"':
			if !inSingle && !inBacktick && (i == 0 || value[i-1] != '\\') {
				inDouble = !inDouble
			}
		case '`':
			if !inSingle && !inDouble {
				inBacktick = !inBacktick
			}
		case '(', '[':
			// Doris RANGE partitions use half-open interval syntax `[("a"), ("b"))`,
			// where `[` is paired with `)`. Treating both `(` and `[` as openers
			// and both `)` and `]` as closers keeps depth balanced across the list.
			if !inSingle && !inDouble && !inBacktick {
				depth++
			}
		case ')', ']':
			if !inSingle && !inDouble && !inBacktick {
				depth--
				if depth == 0 {
					return i
				}
			}
		}
	}
	return -1
}

// summarizePartitionRange 用第一个和最后一个分区定义表示范围。
func summarizePartitionRange(body string) string {
	items := splitTopLevelPartitions(body)
	if len(items) == 0 {
		return ""
	}
	first := items[0]
	last := items[len(items)-1]
	if first == last {
		return first
	}
	return first + " ... " + last
}

// splitTopLevelPartitions 按顶层逗号拆分分区定义，括号内的逗号不拆。
func splitTopLevelPartitions(body string) []string {
	depth := 0
	inSingle, inDouble, inBacktick := false, false, false
	partStart := 0
	items := make([]string, 0)
	for i := 0; i < len(body); i++ {
		switch body[i] {
		case '\'':
			if !inDouble && !inBacktick && (i == 0 || body[i-1] != '\\') {
				inSingle = !inSingle
			}
		case '"':
			if !inSingle && !inBacktick && (i == 0 || body[i-1] != '\\') {
				inDouble = !inDouble
			}
		case '`':
			if !inSingle && !inDouble {
				inBacktick = !inBacktick
			}
		case '(', '[':
			if !inSingle && !inDouble && !inBacktick {
				depth++
			}
		case ')', ']':
			if !inSingle && !inDouble && !inBacktick && depth > 0 {
				depth--
			}
		case ',':
			if !inSingle && !inDouble && !inBacktick && depth == 0 {
				if trimmed := strings.TrimSpace(body[partStart:i]); trimmed != "" {
					items = append(items, trimmed)
				}
				partStart = i + 1
			}
		}
	}
	if trimmed := strings.TrimSpace(body[partStart:]); trimmed != "" {
		items = append(items, trimmed)
	}
	return items
}
