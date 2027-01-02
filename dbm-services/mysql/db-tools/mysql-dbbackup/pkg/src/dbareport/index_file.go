package dbareport

import (
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"dbm-services/common/go-pubpkg/cmutil"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/config"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/cst"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/src/logger"
	"dbm-services/mysql/db-tools/mysql-dbbackup/pkg/util"
)

const (
	// ReMetadata TODO
	ReMetadata = `(.+)(\-metadata)`
	// ReSchema TODO
	ReSchema = `(.+)(\-schema\.sql)`
	// ReSchemaDb TODO
	ReSchemaDb = `(.+)(\-schema\-create\.sql)`
	// ReData TODO
	ReData = `(.+)(\.\d+\.sql)`
	// ReSchemaView TODO
	ReSchemaView = `(.+)(\-schema\-view\.sql)`
	// ReSplitPart like physical.part_0
	ReSplitPart = `(.+)(\.part_\d+)`
	// ReTar tar file with suffix .tar
	ReTar = `(.+)\.tar$`
)

// VarIsStandby global var
var VarIsStandby string

// BackupMetaFileBase index meta info 基础内容
type BackupMetaFileBase struct {
	// BackupId backup uuid 代表一次备份
	BackupId       string `json:"backup_id" db:"backup_id"`
	BackupType     string `json:"backup_type" db:"backup_type"`
	ClusterId      int    `json:"cluster_id" db:"cluster_id"`
	ClusterAddress string `json:"cluster_address" db:"cluster_address"`
	BackupHost     string `json:"backup_host" db:"backup_host"`
	BackupPort     int    `json:"backup_port" db:"backup_port"`
	MysqlRole      string `json:"mysql_role" db:"mysql_role"`
	// ShardValue 分片 id，仅 spider 有用
	ShardValue      int    `json:"shard_value" db:"shard_value"`
	BillId          string `json:"bill_id" db:"bill_id"`
	BkBizId         int    `json:"bk_biz_id" db:"bk_biz_id"`
	MysqlVersion    string `json:"mysql_version" db:"mysql_version"`
	DataSchemaGrant string `json:"data_schema_grant" db:"data_schema_grant"`
	// IsFullBackup 是否包含数据的全备
	IsFullBackup bool `json:"is_full_backup" db:"is_full_backup"`
	// BackupConsistentTime 备份的一致性时间点，逻辑备份是备份开始时间，物理备份是备份结束时间， format time.RFC3339
	BackupConsistentTime time.Time `json:"backup_consistent_time" db:"backup_consistent_time"`
	// BackupBeginTime use time.RFC3339
	BackupBeginTime time.Time `json:"backup_begin_time" db:"backup_begin_time"`
	BackupEndTime   time.Time `json:"backup_end_time" db:"backup_end_time"`
	// ConsistentBackupTime todo 为了字段兼容性，可以删掉
	ConsistentBackupTime time.Time `json:"consistent_backup_time" db:"consistent_backup_time"`
	BackupMethod         string    `json:"backup_method" db:"backup_method"`
	// IsStandby 是否是 standby, yes/no empty means unknown.
	// 因为这个信息是读取的配置文件，不用 true/false 是为了避免读取失败时上报 false
	IsStandby string `json:"is_standby" db:"is_standby"`
}

// IndexContent the content of the index file
// 不包含秘钥
type IndexContent struct {
	BackupMetaFileBase
	// ExtraFields 这里不能展开
	ExtraFields

	// BinlogInfo show slave status / show master status
	BinlogInfo BinlogStatusInfo `json:"binlog_info" db:"binlog_info"`

	FileList []*TarFileItem `json:"file_list" db:"file_list"`

	reData       *regexp.Regexp
	reSchema     *regexp.Regexp
	reSchemaDb   *regexp.Regexp
	reMetadata   *regexp.Regexp
	reSchemaView *regexp.Regexp
	reSplitPart  *regexp.Regexp
	reTar        *regexp.Regexp
}

// TarFileItem 备份打包文件信息
type TarFileItem struct {
	FileName      string   `json:"file_name"`
	FileSize      int64    `json:"file_size"`
	FileType      string   `json:"file_type" enums:"schema,data,metadata,priv"`
	ContainFiles  []string `json:"contain_files"`
	ContainTables []string `json:"contain_tables"`
	// TaskId backup task_id
	TaskId string `json:"task_id"`
}

func (f *TarFileItem) GetDBTables() {

}

// IndexFileItem the associated info of the backup file
// 记录每个表在哪个 tar 文件
type IndexFileItem struct {
	BackupFileName string `json:"backup_file_name"`
	BackupFileSize int64  `json:"backup_file_size"`
	// 备份真实打包后的文件名。扩展：可能是 .priv
	TarFileName string `json:"tar_file_name"`
	// TarFileSize    int64  `json:"tar_file_size"`
	DBTable  string `json:"db_table"`
	FileType string `json:"file_type" enums:"schema,data,metadata,priv"`
}

// ExtraFields 写入 db 的更多信息，json存储
type ExtraFields struct {
	BkCloudId        int    `json:"bk_cloud_id" db:"bk_cloud_id"`
	FileRetentionTag string `json:"file_retention_tag" db:"file_retention_tag"`
	TotalFilesize    uint64 `json:"total_filesize" db:"total_filesize"`
	// TotalSizeKBUncompress 压缩前大小，如果是zstd压缩会提供压缩前大小，-1,0 都是无效值。这不是精确大小，可能存在四舍五入
	TotalSizeKBUncompress int64 `json:"total_size_kb_uncompress" db:"total_size_kb_uncompress"`
	EncryptEnable         bool  `json:"encrypt_enable" db:"encrypt_enable"`
	// StorageEngine 物理备份使用
	StorageEngine string `json:"storage_engine" db:"storage_engine"`
	// TimeZone 备份进程所在机器的时区缩写(time.Now().Zone())，不是 mysqld 的 time_zone 变量，后者见 ServerVariables
	TimeZone string `json:"time_zone" db:"time_zone"`
	// BackupCharset 逻辑备份使用
	BackupCharset string `json:"backup_charset" db:"backup_charset"`
	SqlMode       string `json:"sql_mode" db:"sql_mode"`
	// BinlogFormat binlog_format 为空说明没开 binlog (log_bin=OFF)
	BinlogFormat   string `json:"binlog_format" db:"binlog_format"`
	BinlogRowImage string `json:"binlog_row_image" db:"binlog_row_image"`
	// ServerVariables 备份时实例的部分全局变量，key 见 ServerVariableNames，查询不到的变量不记录
	ServerVariables map[string]string `json:"server_variables,omitempty" db:"server_variables"`
	// BackupTool command name xtrabackup / mydumper / mysqldump
	BackupTool string `json:"backup_tool" db:"backup_tool"`
	// DataDirSizeMB 所备份实例的原始数据目录大小
	DataDirSizeMB uint64 `json:"data_dir_size_mb" db:"data_dir_size_mb"`
	//OriginalBackupDir 原始机器的备份目录
	// 正常不关注这个备份目录，因为文件上传的到远程之后，都是用相对目录
	// 但如果从本地获取备份文件，需要这个目录来定位
	OriginalBackupDir string `json:"original_backup_dir" db:"original_backup_dir"`
	// BackupFilter backup object filter, json string of BackupObjectFilter
	BackupFilter string `json:"backup_filter" db:"backup_filter"`
	// DatabaseList database list that this backup contains. we do not care about table name
	DatabaseList []string `json:"database_list" db:"database_list"`
}

// ServerVariableNames 记录到 ExtraFields.ServerVariables 的全局变量
// map 的 key 固定用这里的名字，查询时按 mysql 版本换成实际的 slave_/replica_ 命名，一次 show global variables 获取
// 新增需要记录的变量加到这里即可
//
//	sql_mode: 和顶层 ExtraFields.SqlMode 冗余
//	time_zone: mysqld 的 time_zone 变量(如 SYSTEM / +08:00)；注意顶层 ExtraFields.TimeZone 是备份进程 time.Now().Zone() 取的
//	system_time_zone: mysqld 启动时获取的操作系统时区(如 CST)
var ServerVariableNames = []string{
	"replica_parallel_type", "slave_parallel_workers", "gtid_mode",
	"sql_mode", "time_zone", "system_time_zone",
}

// BackupObjectFilter 本次备份的库表过滤条件，以 json 字符串存入 ExtraFields.BackupFilter
type BackupObjectFilter struct {
	Databases        string `json:"databases"`
	ExcludeDatabases string `json:"exclude_databases"`
	Tables           string `json:"tables"`
	ExcludeTables    string `json:"exclude_tables"`
	Regex            string `json:"regex"`
}

func (i *IndexContent) JudgeBackupMethod(cnf *config.BackupConfig) {
	i.IsFullBackup = cnf.Public.JudgeIsFullBackup()

	if cnf.Public.BillId != "" {
		if i.IsFullBackup {
			i.BackupMethod = config.BackupFullByTicket
		} else {
			i.BackupMethod = config.BackupPartialByTicket
		}
	} else {
		if i.IsFullBackup {
			i.BackupMethod = config.BackupFullByRegular
			if !cnf.Public.IfBackupData() {
				i.BackupMethod = config.BackupFullWithNodata
			}
		} else {
			i.BackupMethod = config.BackupNonFullByRegular
		}
	}
	i.IsStandby = VarIsStandby
}

func (i *IndexContent) JudgeLogicalFilter(cnf *config.BackupConfig) string {
	// 物理备份目前不支持备份部分库表
	if cnf.Public.BackupType == cst.BackupPhysical {
		return ""
	}
	objFilter := BackupObjectFilter{
		Databases:        cnf.LogicalBackup.Databases,
		ExcludeDatabases: cnf.LogicalBackup.ExcludeDatabases,
		Tables:           cnf.LogicalBackup.Tables,
		ExcludeTables:    cnf.LogicalBackup.ExcludeTables,
		Regex:            cnf.LogicalBackup.Regex,
	}
	if filterBytes, err := json.Marshal(objFilter); err != nil {
		logger.Log.Warnf("marshal backup object filter failed: %s", err.Error())
		i.BackupFilter = ""
	} else {
		i.BackupFilter = string(filterBytes)
	}
	return i.BackupFilter
}

func (r *BackupLogReport) BuildMetaInfo(cnf *config.BackupConfig, metaInfo *IndexContent) error {
	metaInfo.reData = regexp.MustCompile(ReData)
	metaInfo.reSchema = regexp.MustCompile(ReSchema)
	metaInfo.reSchemaDb = regexp.MustCompile(ReSchemaDb)
	metaInfo.reMetadata = regexp.MustCompile(ReMetadata)
	metaInfo.reSchemaView = regexp.MustCompile(ReSchemaView)
	metaInfo.reSplitPart = regexp.MustCompile(ReSplitPart)
	metaInfo.reTar = regexp.MustCompile(ReTar)
	return nil
}

// AppendFileList append a IndexFileItem into IndexFileItem[]
func (i *IndexContent) AppendFileList(f TarFileItem) {
	i.FileList = append(i.FileList, &f)
}

func (i *IndexContent) ParseTableSchema(fileName string) (db string, table string, err error) {
	fileMeta := IndexFileItem{BackupFileName: fileName}
	i.parseTableSchema(&fileMeta)
	if fileMeta.FileType == cst.FileData || fileMeta.FileType == cst.FileSchema {
		if strings.Contains(fileMeta.DBTable, ".") {
			return cmutil.GetDbTableName(fileMeta.DBTable)
		} else {
			return fileMeta.DBTable, "", nil
		}
	}
	return "", "", nil
}

// parseTableSchema 从 mydumper 文件名里解析出库表和文件类型
// 注意这里不是特别精确，比如 tablename 包含非英文字符，mydumper 会用 mydumper_ 来作为文件名
func (i *IndexContent) parseTableSchema(f *IndexFileItem) {
	var matches []string
	if matches = i.reData.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileData
		f.DBTable = matches[1]
	} else if matches = i.reSchema.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileSchema
		f.DBTable = matches[1]
	} else if matches = i.reSchemaDb.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileSchema
		f.DBTable = matches[1]
	} else if matches = i.reMetadata.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileMetadata
	} else if matches = i.reSchemaView.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileSchema
	} else if strings.HasSuffix(f.BackupFileName, cst.SuffixPriv) {
		f.FileType = cst.FilePriv
	} else if matches = i.reSplitPart.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FilePart
	} else if matches = i.reTar.FindStringSubmatch(f.BackupFileName); len(matches) == 3 {
		f.FileType = cst.FileTar
	} else {
		f.FileType = cst.FileOther
	}
}

// SaveIndexContent record some server info and fileIndex info,
// and then write these content to [targetName].index
func (i *IndexContent) SaveIndexContent(indexFilePath string) error {
	contentJson, err := json.Marshal(i)
	if err != nil {
		logger.Log.Error("Failed to marshal json encoding data from IndexContent, err: ", err)
		return err
	}
	indexFile, err := os.OpenFile(indexFilePath, os.O_RDWR|os.O_CREATE|os.O_TRUNC, 0666)
	if err != nil {
		logger.Log.Error("failed to create index file: ", indexFilePath)
		return err
	}
	defer func() {
		_ = indexFile.Close()
	}()

	_, err = indexFile.Write(contentJson)
	if err != nil {
		logger.Log.Error("Failed to write json encoding data into Index file :", indexFilePath, ", err: ", err)
		return err
	}
	return nil
}

// AddPrivFileItem add .priv to index file
func (i *IndexContent) AddPrivFileItem(targetFilePath string) {
	privFile := targetFilePath + cst.SuffixPriv
	if exists, fSize, _ := util.FileExistReturnSize(privFile); exists {
		privFilename := filepath.Base(privFile)
		tarFileItem := TarFileItem{FileName: privFilename, FileSize: fSize, FileType: cst.FilePriv}
		i.AppendFileList(tarFileItem)
	} else {
		logger.Log.Warnf("collect info failed to find priv file: %s", privFile)
	}
}

// AddIndexFileItem index file 记录自身信息
func (i *IndexContent) AddIndexFileItem(targetFilePath string) {
	var indexFile = targetFilePath
	if !strings.HasSuffix(targetFilePath, cst.SuffixIndex) {
		indexFile = targetFilePath + cst.SuffixIndex
	}
	if exists, fSize, _ := util.FileExistReturnSize(indexFile); exists {
		indexFilename := filepath.Base(indexFile)
		tarFileItem := TarFileItem{FileName: indexFilename, FileSize: fSize, FileType: cst.FileIndex}
		i.AppendFileList(tarFileItem)
	} else {
		logger.Log.Warnf("collect info failed to find index file: %s", indexFile)
	}
}
