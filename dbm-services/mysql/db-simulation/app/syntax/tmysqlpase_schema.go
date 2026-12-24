/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 */

package syntax

import (
	"strings"

	"github.com/samber/lo"

	util "dbm-services/common/go-pubpkg/cmutil"
)

const (
	// AlterTypeAddColumn add_column
	AlterTypeAddColumn = "add_column"
	// AlterTypeDropColumn drop_column
	AlterTypeDropColumn = "drop_column"
	// AlterTypeDropKey drop_key
	AlterTypeDropKey = "drop_key"
	// AlterTypeTableOptions table_options
	AlterTypeTableOptions = "table_options"
	// AlterActionConvert CONVERT TO CHARACTER SET
	AlterActionConvert = "convert"
	// HighRiskConvertCharset CONVERT TO 派生的高危类型 / 额外文案 key
	HighRiskConvertCharset = "convert_charset"
	// SQLTypeCreateTable is create table sql
	SQLTypeCreateTable = "create_table"
	// SQLTypeCreateDb ise create database sql
	SQLTypeCreateDb = "create_db"
	// SQLTypeCreateFunction is create function sql
	SQLTypeCreateFunction = "create_function"
	// SQLTypeDropFunction is drop function sql
	SQLTypeDropFunction = "drop_function"
	// SQLTypeCreateSpFunction is create sp function sql
	SQLTypeCreateSpFunction = "create_spfunction"
	// SQLTypeCreateTrigger is create trigger sql
	SQLTypeCreateTrigger = "create_trigger"
	// SQLTypeDropTrigger is drop trigger sql
	SQLTypeDropTrigger = "drop_trigger"
	// SQLTypeCreateEvent  is create event sql
	SQLTypeCreateEvent = "create_event"
	// SQLTypeDropEvent is drop event sql
	SQLTypeDropEvent = "drop_event"
	// SQLTypeCreateProcedure is create procedure sql
	SQLTypeCreateProcedure = "create_procedure"
	// SQLTypeDropProcedure is drop procedure sql
	SQLTypeDropProcedure = "drop_procedure"
	// SQLTypeCreateView is create view sql
	SQLTypeCreateView = "create_view"
	// SQLTypeDropView is drop view sql
	SQLTypeDropView = "drop_view"
	// SQLTypeRenameTable is rename table sql
	SQLTypeRenameTable = "rename_table"
	// SQLTypeInsert is insert sql
	SQLTypeInsert = "insert"
	// SQLTypeReplace is replace sql
	SQLTypeReplace = "replace"
	// SQLTypeAlterTable is alter table sql
	SQLTypeAlterTable = "alter_table"
	// SQLTypeDelete is delete sql
	SQLTypeDelete = "delete"
	// SQLTypeDeleteMulti is multi-table delete sql
	SQLTypeDeleteMulti = "delete_multi"
	// SQLTypeUpdate is update sql
	SQLTypeUpdate = "update"
	// SQLTypeUpdateMulti is multi-table update sql
	SQLTypeUpdateMulti = "update_multi"
	// SQLTypeUseDb is use db sql
	SQLTypeUseDb = "change_db"
	// SQLTypeInsertSelect insert select sql
	SQLTypeInsertSelect = "insert_select"
	// SQLTypeReplaceSelect replace select sql
	SQLTypeReplaceSelect = "replace_select"
	// SQLTypeDropTable drop table sql
	SQLTypeDropTable = "drop_table"
	// SQLTypeTruncate truncate table sql
	SQLTypeTruncate = "truncate"
	// SQLTypeCreateIndex is create table sql
	SQLTypeCreateIndex = "create_index"
	// SQLTypeSetOption is set option sql
	SQLTypeSetOption = "set_option"
	// SQLTypeDropIndex is drop index sql
	SQLTypeDropIndex = "drop_index"
	// SQLTypeAlterDb is alter db sql
	SQLTypeAlterDb = "alter_db"
	// SQLTypeFlush is flush sql
	SQLTypeFlush = "flush"
	// SQLTypeSelect is select sql
	SQLTypeSelect = "select"
)

// NotAllowedDefaultValColMap 不允许默认值的字段
var NotAllowedDefaultValColMap map[string]struct{}

func init() {
	NotAllowedDefaultValColMap = lo.SliceToMap([]string{"json", "tinyblob", "blob", "mediumblob", "longblob"},
		func(s string) (string, struct{}) {
			return s, struct{}{}
		})
}

// ColDef mysql column definition
type ColDef struct {
	Type                string               `json:"type"`
	ColName             string               `json:"col_name"`
	DataType            string               `json:"data_type"`
	FieldLength         int                  `json:"field_length"`
	Nullable            bool                 `json:"nullable"`
	DefaultSpecified    bool                 `json:"default_specified"`
	DefaultVal          *DefaultVal          `json:"default_val"`
	AutoIncrement       bool                 `json:"auto_increment"`
	UniqueKey           bool                 `json:"unique_key"`
	PrimaryKey          bool                 `json:"primary_key"`
	Comment             string               `json:"comment"`
	CharacterSet        string               `json:"character_set"`
	Collate             string               `json:"collate"`
	ReferenceDefinition *ReferenceDefinition `json:"reference_definition"`
}

// IsNotAllowDefaultValCol tendbcluster 不允许某些类型的字段存在默认值的字段
func (c ColDef) IsNotAllowDefaultValCol() bool {
	if _, ok := NotAllowedDefaultValColMap[c.DataType]; ok {
		if c.DefaultVal != nil {
			return true
		}
	}
	return false
}

// HasInvalidJsonDefault 检查 JSON 字段是否设置了无效的默认值
// 无效的默认值包括：字符串 'null'（DEFAULT 'null'）、空字符串 ”（DEFAULT ”）
// 有效的默认值包括：DEFAULT NULL（NULL 关键字，MySQL 5.7 仅允许此形态）、
// MySQL 8.0.13+ 的表达式默认值（如 DEFAULT (JSON_ARRAY())、DEFAULT ('[]') 等）
func (c ColDef) HasInvalidJsonDefault() bool {
	// 只检查 JSON 类型的字段
	if c.DataType != "json" {
		return false
	}
	// 如果设置了默认值，检查是否为无效值
	if c.DefaultVal != nil {
		trimmedValue := strings.TrimSpace(c.DefaultVal.Value)
		// 检查默认值是否为字符串 'null'（对应 SQL: DEFAULT 'null'，不是有效的 JSON）
		if strings.ToLower(trimmedValue) == "null" {
			return true
		}
		// 检查默认值是否为空字符串（对应 SQL: DEFAULT ''，不是有效的 JSON）
		if trimmedValue == "" {
			return true
		}
	}
	return false
}

// DefaultVal column default value
type DefaultVal struct {
	Type  string `json:"type"`
	Value string `json:"value"`
}

// ReferenceDefinition foreign key reference definition
// 对应 ColDef / KeyDef 中 reference_definition 字段，描述外键引用目标
// JSON 中 ref_db / on_delete / on_update 可能为 null，按本文件其它可空字符串字段
// （如 Comment / CharacterSet）的惯例统一用 string 接收 null（反序列化为 ""）
type ReferenceDefinition struct {
	RefDb      string   `json:"ref_db"`
	RefTable   string   `json:"ref_table"`
	RefColumns []string `json:"ref_columns"`
	OnDelete   string   `json:"on_delete"`
	OnUpdate   string   `json:"on_update"`
}

// KeyDef mysql index definition
type KeyDef struct {
	Type     string `json:"type"`
	KeyName  string `json:"key_name"`
	KeyParts []struct {
		ColName string `json:"col_name"`
		KeyLen  int    `json:"key_len"`
	} `json:"key_parts"`
	KeyAlg              string               `json:"key_alg"`
	UniqueKey           bool                 `json:"unique_key"`
	PrimaryKey          bool                 `json:"primary_key"`
	Comment             string               `json:"comment"`
	ForeignKey          bool                 `json:"foreign_key"`
	ReferenceDefinition *ReferenceDefinition `json:"reference_definition"`
}

// TableOption mysql table option definition
type TableOption struct {
	Key   string      `json:"key"`
	Value interface{} `json:"value"`
}

// ConvertTableOptionToMap convert table option to map
func ConvertTableOptionToMap(options []TableOption) map[string]interface{} {
	r := make(map[string]interface{})
	for _, v := range options {
		if !util.IsEmpty(v.Key) {
			r[v.Key] = v.Value
		}
	}
	return r
}

// CommDDLResult mysql common ddl tmysqlparse result
type CommDDLResult struct {
	QueryID   int    `json:"query_id"`
	Command   string `json:"command"`
	DbName    string `json:"db_name"`
	TableName string `json:"table_name"`
}

// CreateTableResult  tmysqlparse create table result
type CreateTableResult struct {
	QueryID             int    `json:"query_id"`
	Command             string `json:"command"`
	DbName              string `json:"db_name"`
	TableName           string `json:"table_name"`
	IsTemporary         bool   `json:"is_temporary"`
	IfNotExists         bool   `json:"if_not_exists"`
	IsCreateTableLike   bool   `json:"is_create_table_like"`
	IsCreateTableSelect bool   `json:"is_create_table_select"`
	CreateDefinitions   struct {
		ColDefs []ColDef `json:"col_defs"`
		KeyDefs []KeyDef `json:"key_defs"`
	} `json:"create_definitions"`
	TableOptions     []TableOption          `json:"table_options,omitempty"`
	TableOptionMap   map[string]interface{} `json:"-"`
	PartitionOptions interface{}            `json:"partition_options"`
}

// CreateDBResult tmysqlparse create db result
type CreateDBResult struct {
	QueryID      int    `json:"query_id"`
	Command      string `json:"command"`
	DbName       string `json:"db_name"`
	CharacterSet string `json:"character_set"`
	Collate      string `json:"collate"`
}

// AlterTableResult tmysqlparse alter table result
type AlterTableResult struct {
	QueryID          int            `json:"query_id"`
	Command          string         `json:"command"`
	DbName           string         `json:"db_name"`
	TableName        string         `json:"table_name"`
	AlterCommands    []AlterCommand `json:"alter_commands"`
	PartitionOptions interface{}    `json:"partition_options"`
}

// AlterCommand tmysqlparse alter table result
type AlterCommand struct {
	Type         string        `json:"type"`
	Action       string        `json:"action,omitempty"` // table_options: convert / default
	ColDef       ColDef        `json:"col_def,omitempty"`
	After        string        `json:"after,omitempty"`
	KeyDef       KeyDef        `json:"key_def,omitempty"`
	DropPrimary  bool          `json:"drop_primary,omitempty"`
	DropForeign  bool          `json:"drop_foreign,omitempty"`
	DbName       string        `json:"db_name,omitempty"`
	TableName    string        `json:"table_name,omitempty"`
	OldKeyName   string        `json:"old_key_name,omitempty"`
	NewKeyName   string        `json:"new_key_name,omitempty"`
	TableOptions []TableOption `json:"table_options,omitempty"`
	Algorithm    string        `json:"algorithm,omitempty"`
	Lock         string        `json:"lock,omitempty"`
}

// ChangeDbResult TmysqlParse change db result
type ChangeDbResult struct {
	QueryID int    `json:"query_id"`
	Command string `json:"command"`
	DbName  string `json:"db_name"`
}

// ErrorResult syntax error result
type ErrorResult struct {
	QueryID   int    `json:"query_id"`
	Command   string `json:"command"`
	ErrorCode int    `json:"error_code,omitempty"`
	ErrorMsg  string `json:"error_msg,omitempty"`
}

// ParseBase parse base
type ParseBase struct {
	QueryId     int    `json:"query_id"`
	Command     string `json:"command"`
	QueryString string `json:"query_string,omitempty"`
}

// ParseLineQueryBase parse line query base
type ParseLineQueryBase struct {
	QueryId         int    `json:"query_id"`
	Command         string `json:"command"`
	DbName          string `json:"db_name,omitempty"`
	QueryString     string `json:"query_string,omitempty"`
	ErrorCode       int    `json:"error_code,omitempty"`
	ErrorMsg        string `json:"error_msg,omitempty"`
	MinMySQLVersion int    `json:"min_mysql_version"`
	MaxMySQLVersion int    `json:"max_my_sql_version"`
	HasSubQuery     bool   `json:"has_subquery,omitempty"`
	Line            int64  `json:"line"`
	ErrorLine       int64  `json:"error_line"`
}

// sysDbNames 系统库名列表（统一用于顶层库名与跨库/子查询引用拦截）
var sysDbNames = []string{"mysql", "db_infobase", "test", "information_schema", "performance_schema", "sys"}

// isSysDbName 判断库名是否为系统库（大小写无关）
func isSysDbName(db string) bool {
	return lo.Contains(sysDbNames, strings.ToLower(db))
}

// IsSysDb sql modify target db is sys db
func (p ParseLineQueryBase) IsSysDb() bool {
	return isSysDbName(p.DbName)
}

// UserHost user host
type UserHost struct {
	User string `json:"user"`
	Host string `json:"host"`
}

// CreateView tmysqlparse create view result
type CreateView struct {
	ParseBase
	DbName      string   `json:"db_name,omitempty"`
	ViewName    string   `json:"view_name,omitempty"`
	FieldNames  []string `json:"field_names,omitempty"`
	Definer     UserHost `json:"definer,omitempty"`
	Algorithm   string   `json:"algorithm,omitempty"`
	SqlSecurity string   `json:"sql_security,omitempty"`
	AsSelect    string   `json:"as_select,omitempty"`
	CheckOption string   `json:"check_option,omitempty"`
}

// CreateProcedure tmysqlparse create procedure result
type CreateProcedure struct {
	ParseBase
	Definer     UserHost `json:"definer,omitempty"`
	SpName      string   `json:"sp_name,omitempty"`
	SqlSecurity string   `json:"sql_security,omitempty"`
	DataAccess  string   `json:"data_access,omitempty"`
}

// CreateTrigger  tmysqlparse create trigger result
type CreateTrigger struct {
	ParseBase
	Definer      UserHost `json:"definer,omitempty"`
	TriggerName  string   `json:"trigger_name,omitempty"`
	TableName    string   `json:"table_name"`
	TriggerEvent string   `json:"trigger_event"`
}

// CreateFunction tmysqlparse create function result
type CreateFunction struct {
	ParseBase
	Definer UserHost `json:"definer,omitempty"`
}

// CreateEvent  tmysqlparse create event result
type CreateEvent struct {
	ParseBase
	Definer UserHost `json:"definer,omitempty"`
}

// CreateIndex  tmysqlparse create index result
type CreateIndex struct {
	ParseBase
	DbName    string   `json:"db_name,omitempty"`
	TableName string   `json:"table_name"`
	KeyDefs   []KeyDef `json:"key_defs"`
	Algorithm string   `json:"algorithm,omitempty"`
	Lock      string   `json:"lock,omitempty"`
}

// UnionInfo 描述 SELECT 中的 UNION 结构信息
type UnionInfo struct {
	Present  bool `json:"present"`
	Branches int  `json:"branches"`
}

// PredicateFeatures 描述 WHERE 谓词的启发式特征
type PredicateFeatures struct {
	HasOr        bool `json:"has_or"`
	HasTautology bool `json:"has_tautology"`
}

// SubqueryInfo 描述 DML/SELECT 中提取的子查询节点
type SubqueryInfo struct {
	Source string        `json:"source,omitempty"`
	Select *SelectClause `json:"select,omitempty"`
}

// SelectQueryBlock 描述 UNION 中单个查询块的解析结果
type SelectQueryBlock struct {
	TableReferences []TableReference `json:"table_references,omitempty"`
	HasWhere        bool             `json:"has_where"`
	HasLimit        bool             `json:"has_limit"`
	Limit           *int64           `json:"limit,omitempty"`
	HasSelectStar   bool             `json:"has_select_star"`
}

// SelectClause 描述 SELECT 语句或其子查询的完整语义字段
type SelectClause struct {
	TableReferences    []TableReference   `json:"table_references,omitempty"`
	AllTableReferences []TableReference   `json:"all_table_references,omitempty"`
	HasWhere           bool               `json:"has_where"`
	HasLimit           bool               `json:"has_limit"`
	Limit              *int64             `json:"limit,omitempty"`
	HasSelectStar      bool               `json:"has_select_star"`
	IntoTarget         string             `json:"into_target,omitempty"`
	DangerousFunctions []string           `json:"dangerous_functions,omitempty"`
	LockOption         string             `json:"lock_option,omitempty"`
	Union              *UnionInfo         `json:"union,omitempty"`
	PredicateFeatures  *PredicateFeatures `json:"predicate_features,omitempty"`
	QueryBlocks        []SelectQueryBlock `json:"query_blocks,omitempty"`
	Subqueries         []SubqueryInfo     `json:"subqueries,omitempty"`
}

// tableRefParseLine 轻量按需反序列化结构，用于提取多表 DML、SELECT 与子查询的基表引用
type tableRefParseLine struct {
	Tables             []TableReference `json:"tables,omitempty"`
	TableReferences    []TableReference `json:"table_references,omitempty"`
	AllTableReferences []TableReference `json:"all_table_references,omitempty"`
	Subqueries         []SubqueryInfo   `json:"subqueries,omitempty"`
}

// SelectResult tmysqlparse select 解析结果
type SelectResult struct {
	ParseBase
	SelectClause
}

// InsertResult tmysqlparse insert/replace/insert_select/replace_select 解析结果
type InsertResult struct {
	ParseBase
	DbName      string         `json:"db_name,omitempty"`
	TableName   string         `json:"table_name"`
	HasSubQuery bool           `json:"has_subquery,omitempty"`
	Subqueries  []SubqueryInfo `json:"subqueries,omitempty"`
}

// DeleteResult tmysqlparse delete result
type DeleteResult struct {
	ParseBase
	DbName      string           `json:"db_name,omitempty"`
	TableName   string           `json:"table_name"`
	Tables      []TableReference `json:"tables,omitempty"`
	HasWhere    bool             `json:"has_where"`
	Limit       int              `json:"limit"`
	HasSubQuery bool             `json:"has_subquery,omitempty"`
	Subqueries  []SubqueryInfo   `json:"subqueries,omitempty"`
}

// UpdateResult tmysqlparse update result
type UpdateResult struct {
	ParseBase
	DbName           string           `json:"db_name,omitempty"`
	TableName        string           `json:"table_name"`
	Tables           []TableReference `json:"tables,omitempty"`
	UpdateLockOption string           `json:"update_lock_option"`
	HasIgnore        bool             `json:"has_ignore"`
	HasWhere         bool             `json:"has_where"`
	Limit            int              `json:"limit"`
	HasSubQuery      bool             `json:"has_subquery,omitempty"`
	Subqueries       []SubqueryInfo   `json:"subqueries,omitempty"`
}

// ParseIncludeTableBase parse include table
type ParseIncludeTableBase struct {
	QueryID         int              `json:"query_id"`
	Command         string           `json:"command"`
	DbName          string           `json:"db_name"`
	TableName       string           `json:"table_name"`
	TableReferences []TableReference `json:"table_references,omitempty"`
	QueryString     string           `json:"query_string,omitempty"`
	QueryDigestText string           `json:"query_digest_text,omitempty"`
	ErrorCode       int              `json:"error_code,omitempty"`
	ErrorMsg        string           `json:"error_msg,omitempty"`
	Line            int64            `json:"line,omitempty"`
	ErrorLine       int64            `json:"error_line"`
	ShardKey        *string          `json:"shard_key,omitempty"`
}

type RenameTableResult struct {
	ParseBase
	QueryDigestText  string           `json:"query_digest_text"`
	QueryDigestMd5   string           `json:"query_digest_md5"`
	RenameTablePairs RenameTablePairs `json:"rename_table_pairs"`
}

// RenameTablePair represents a pair of old/new table names for RENAME TABLE
type RenameTablePair struct {
	OldName string `json:"old_name"`
	NewName string `json:"new_name"`
}

// RenameTablePairs is a slice of RenameTablePair for bulk renames
type RenameTablePairs []RenameTablePair

// TableReference tmysqlparse 输出的表引用
type TableReference struct {
	DbName    string `json:"db_name"`
	TableName string `json:"table_name"`
	Role      string `json:"role,omitempty"`
}

// InjectParseLine 注入检测使用的解析行（覆盖 select/子查询的语义字段与表引用）
type InjectParseLine struct {
	QueryId            int                `json:"query_id"`
	Command            string             `json:"command"`
	DbName             string             `json:"db_name,omitempty"`
	TableName          string             `json:"table_name,omitempty"`
	QueryString        string             `json:"query_string,omitempty"`
	QueryDigestText    string             `json:"query_digest_text,omitempty"`
	ErrorCode          int                `json:"error_code,omitempty"`
	ErrorMsg           string             `json:"error_msg,omitempty"`
	HasSubQuery        bool               `json:"has_subquery,omitempty"`
	TableReferences    []TableReference   `json:"table_references,omitempty"`
	AllTableReferences []TableReference   `json:"all_table_references,omitempty"`
	Tables             []TableReference   `json:"tables,omitempty"`
	Subqueries         []SubqueryInfo     `json:"subqueries,omitempty"`
	Union              *UnionInfo         `json:"union,omitempty"`
	DangerousFunctions []string           `json:"dangerous_functions,omitempty"`
	IntoTarget         string             `json:"into_target,omitempty"`
	HasComments        bool               `json:"has_comments,omitempty"`
	PredicateFeatures  *PredicateFeatures `json:"predicate_features,omitempty"`
	MinMySQLVersion    int                `json:"min_mysql_version"`
	MaxMySQLVersion    int                `json:"max_my_sql_version"`
}

// InjectCheckResult 注入检测结果
type InjectCheckResult struct {
	IsInject bool   `json:"is_inject"`
	Reason   string `json:"reason"`
}
