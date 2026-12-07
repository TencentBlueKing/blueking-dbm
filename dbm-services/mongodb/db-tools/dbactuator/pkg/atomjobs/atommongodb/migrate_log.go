package atommongodb

import (
	"archive/tar"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/toolkit/logical"

	"github.com/pkg/errors"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"go.mongodb.org/mongo-driver/mongo/readpref"
)

const (
	migrateLogOpCatalog       = "catalog"
	migrateLogOpUpload        = "upload"
	catalogActuatorDetailCap  = 50
	migrateLogFileDefaultPerm = 0644
)

// mongoMigrateLogParam 采集迁移库表清单写入日志文件并输出 summary，或打包上传迁移日志到制品库。
type mongoMigrateLogParam struct {
	Op            string            `json:"op"`
	IP            string            `json:"ip"`
	Port          int               `json:"port"`
	AdminUsername string            `json:"adminUsername"`
	AdminPassword string            `json:"adminPassword"`
	NsFilter      NsFilterArg       `json:"nsFilter"`
	Namespaces    []string          `json:"namespaces,omitempty"`
	LogFile       string            `json:"logFile"`
	WorkDir       string            `json:"workDir"`
	ArchiveFile   string            `json:"archiveFile"`
	ExtraFiles    []string          `json:"extraFiles,omitempty"`
	Meta          map[string]string `json:"meta,omitempty"`
	UploadDetail  UploadBkRepoParam `json:"upload_detail"`
}

type migrateCollInfo struct {
	DB           string         `json:"db"`
	Collection   string         `json:"collection"`
	NS           string         `json:"ns"`
	Type         string         `json:"type"`
	Docs         int64          `json:"docs"`
	DataBytes    int64          `json:"dataBytes"`
	StorageBytes int64          `json:"storageBytes"`
	IndexBytes   int64          `json:"indexBytes"`
	IndexCount   int            `json:"indexCount"`
	Sharded      bool           `json:"sharded"`
	ShardKey     string         `json:"shardKey,omitempty"`
	ChunkCount   int            `json:"chunkCount,omitempty"`
	ShardChunks  map[string]int `json:"shardChunks,omitempty"`
}

type migrateDBSummary struct {
	DB           string `json:"db"`
	Collections  int    `json:"collections"`
	Sharded      int    `json:"sharded"`
	Docs         int64  `json:"docs"`
	DataBytes    int64  `json:"dataBytes"`
	StorageBytes int64  `json:"storageBytes"`
	IndexBytes   int64  `json:"indexBytes"`
	IndexCount   int    `json:"indexCount"`
}

type migrateCatalogReport struct {
	GeneratedAt  string             `json:"generatedAt"`
	IsSharded    bool               `json:"isSharded"`
	Meta         map[string]string  `json:"meta,omitempty"`
	DBCount      int                `json:"dbCount"`
	CollCount    int                `json:"collCount"`
	ShardedCount int                `json:"shardedCount"`
	TotalDocs    int64              `json:"totalDocs"`
	TotalData    int64              `json:"totalDataBytes"`
	TotalStorage int64              `json:"totalStorageBytes"`
	TotalIndex   int64              `json:"totalIndexBytes"`
	TotalIndexes int                `json:"totalIndexCount"`
	Databases    []migrateDBSummary `json:"databases"`
	Collections  []migrateCollInfo  `json:"collections"`
}

type mongoMigrateLogJob struct {
	BaseJob
	param *mongoMigrateLogParam
}

// NewMongoMigrateLogJob 实例化迁移日志原子任务。
func NewMongoMigrateLogJob() jobruntime.JobRunner {
	return &mongoMigrateLogJob{}
}

func (s *mongoMigrateLogJob) Name() string {
	return "mongodb_migrate_log"
}

func (s *mongoMigrateLogJob) Param() string {
	raw, _ := json.MarshalIndent(mongoMigrateLogParam{}, "", "\t")
	return string(raw)
}

func (s *mongoMigrateLogJob) Init(runtime *jobruntime.JobGenericRuntime) error {
	s.runtime = runtime
	if err := json.Unmarshal([]byte(s.runtime.PayloadDecoded), &s.param); err != nil {
		return errors.Wrap(err, "payload json.Unmarshal failed")
	}
	switch s.param.Op {
	case migrateLogOpCatalog:
		if s.param.IP == "" || s.param.Port <= 0 {
			return errors.New("ip and port are required for op=catalog")
		}
		if strings.TrimSpace(s.param.LogFile) == "" {
			return errors.New("logFile is required for op=catalog")
		}
	case migrateLogOpUpload:
		if strings.TrimSpace(s.param.WorkDir) != "" {
			if err := validateMongoShakeWorkDir(s.param.WorkDir); err != nil {
				return err
			}
		} else if len(s.param.ExtraFiles) == 0 {
			return errors.New("workDir or extraFiles is required for op=upload")
		} else if strings.TrimSpace(s.param.ArchiveFile) == "" {
			return errors.New("archiveFile is required when workDir is empty")
		}
	default:
		return errors.Errorf("op must be catalog or upload, got %s", s.param.Op)
	}
	return nil
}

func (s *mongoMigrateLogJob) Run() error {
	switch s.param.Op {
	case migrateLogOpCatalog:
		return s.runCatalog()
	case migrateLogOpUpload:
		return s.runUpload()
	default:
		return errors.Errorf("unknown op %s", s.param.Op)
	}
}

func (s *mongoMigrateLogJob) logInfo(format string, args ...interface{}) {
	if s.runtime == nil || s.runtime.Logger == nil {
		return
	}
	s.runtime.Logger.Info(format, args...)
}

func (s *mongoMigrateLogJob) logWarn(format string, args ...interface{}) {
	if s.runtime == nil || s.runtime.Logger == nil {
		return
	}
	s.runtime.Logger.Warn(format, args...)
}

func (s *mongoMigrateLogJob) runCatalog() error {
	client, err := connectMigrateCatalogSource(
		s.param.IP, s.param.Port, s.param.AdminUsername, s.param.AdminPassword,
	)
	if err != nil {
		return err
	}
	defer client.Disconnect(context.Background())

	report, err := collectMigrateCatalog(client, s.param.NsFilter, s.param.Namespaces, s.param.Meta, s.logWarn)
	if err != nil {
		return err
	}
	logText := formatMigrateCatalogLog(report)
	if err = os.MkdirAll(filepath.Dir(s.param.LogFile), 0750); err != nil {
		return errors.Wrap(err, "mkdir migrate catalog log dir")
	}
	if err = os.WriteFile(s.param.LogFile, []byte(logText), migrateLogFileDefaultPerm); err != nil {
		return errors.Wrap(err, "write migrate catalog log")
	}
	s.logCatalogSummary(report, s.param.LogFile)
	return s.uploadIfConfigured(s.param.LogFile, "migrate catalog log")
}

func (s *mongoMigrateLogJob) runUpload() error {
	files := collectWorkDirLogFiles(s.param.WorkDir, s.param.ExtraFiles)
	if len(files) == 0 {
		s.logWarn("no migrate log files found (workDir=%s); skip upload", s.param.WorkDir)
		return nil
	}
	archivePath := strings.TrimSpace(s.param.ArchiveFile)
	if archivePath == "" {
		rootID := strings.TrimSpace(s.param.Meta["root_id"])
		if rootID == "" {
			rootID = filepath.Base(s.param.WorkDir)
		}
		archivePath = filepath.Join(s.param.WorkDir, fmt.Sprintf("migrate-logs-%s.tar.gz", rootID))
	}
	totalRaw, err := writeMigrateLogsTarGz(archivePath, files)
	if err != nil {
		return err
	}
	var archiveSize int64
	if info, statErr := os.Stat(archivePath); statErr == nil {
		archiveSize = info.Size()
	}
	names := make([]string, 0, len(files))
	for _, f := range files {
		names = append(names, fmt.Sprintf("%s(%s)", f.ArchiveName, formatBytes(f.Size)))
	}
	s.logInfo(
		"migrate logs packed: archive=%s archive_size=%s raw_size=%s files=%d [%s]",
		archivePath, formatBytes(archiveSize), formatBytes(totalRaw), len(files), strings.Join(names, ", "),
	)
	return s.uploadIfConfigured(archivePath, "migrate log archive")
}

func (s *mongoMigrateLogJob) uploadIfConfigured(filePath, label string) error {
	fs := s.param.UploadDetail.FileServer
	if strings.TrimSpace(fs.URL) == "" {
		s.logInfo("%s written locally to %s (upload deferred or bkrepo not configured)", label, filePath)
		return nil
	}
	if err := s.param.UploadDetail.Upload(filePath); err != nil {
		return errors.Wrapf(err, "upload %s to bkrepo", label)
	}
	remotePath := formatBkRepoPath(fs, filepath.Base(filePath))
	s.logInfo("%s uploaded to bkrepo: %s", label, remotePath)
	return nil
}

func formatBkRepoPath(fs FileServer, fileName string) string {
	parts := []string{}
	for _, seg := range []string{fs.Project, fs.Bucket, fs.UploadPath, fileName} {
		trimmed := strings.Trim(strings.TrimSpace(seg), "/")
		if trimmed != "" {
			parts = append(parts, trimmed)
		}
	}
	return "/" + strings.Join(parts, "/")
}

func connectMigrateCatalogSource(ip string, port int, user, pass string) (*mongo.Client, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	uri := fmt.Sprintf("mongodb://%s:%s@%s:%d/admin", url.QueryEscape(user), url.QueryEscape(pass), ip, port)
	opt := options.Client().ApplyURI(uri).
		SetReadPreference(readpref.SecondaryPreferred()).
		SetServerSelectionTimeout(30 * time.Second)
	client, err := mongo.Connect(ctx, opt)
	if err != nil {
		return nil, errors.Wrap(err, "connect catalog source")
	}
	if err = client.Ping(ctx, readpref.SecondaryPreferred()); err != nil {
		_ = client.Disconnect(context.Background())
		return nil, errors.Wrap(err, "ping catalog source")
	}
	return client, nil
}

func collectMigrateCatalog(
	client *mongo.Client,
	nsFilter NsFilterArg,
	namespaces []string,
	meta map[string]string,
	warnf func(string, ...interface{}),
) (migrateCatalogReport, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()

	var hello bson.Raw
	isSharded := false
	if err := client.Database("admin").RunCommand(ctx, bson.D{{Key: "isMaster", Value: 1}}).Decode(&hello); err == nil {
		if msg, ok := hello.Lookup("msg").StringValueOK(); ok && msg == "isdbgrid" {
			isSharded = true
		}
	}

	shardedByNS := map[string]shardedCollSpec{}
	if isSharded {
		specs, err := listShardedCollections(client)
		if err != nil {
			warnf("listShardedCollections for catalog failed: %v", err)
		} else {
			for _, spec := range specs {
				shardedByNS[spec.NS] = spec
			}
		}
	}

	dbRes, err := client.ListDatabases(ctx, bson.D{})
	if err != nil {
		return migrateCatalogReport{}, errors.Wrap(err, "listDatabases")
	}
	dbNames := make([]string, 0, len(dbRes.Databases))
	for _, dbInfo := range dbRes.Databases {
		if isSystemShardedNS(dbInfo.Name + ".placeholder") {
			continue
		}
		dbNames = append(dbNames, dbInfo.Name)
	}
	sort.Strings(dbNames)

	filter := logical.NewNsFilter(nsFilter.DbList, nsFilter.IgnoreDbList, nsFilter.ColList, nsFilter.IgnoreColList)
	var cleanNS []string
	for _, ns := range namespaces {
		if trimmed := strings.TrimSpace(ns); trimmed != "" {
			cleanNS = append(cleanNS, trimmed)
		}
	}

	var colls []migrateCollInfo
	for _, dbName := range dbNames {
		if !filter.IsDbMatched(dbName) {
			continue
		}
		cur, listErr := client.Database(dbName).ListCollections(ctx, bson.D{})
		if listErr != nil {
			return migrateCatalogReport{}, errors.Wrapf(listErr, "listCollections %s", dbName)
		}
		type rawColl struct {
			Name string `bson:"name"`
			Type string `bson:"type"`
		}
		var dbColls []rawColl
		for cur.Next(ctx) {
			var item rawColl
			if err = cur.Decode(&item); err != nil {
				cur.Close(ctx)
				return migrateCatalogReport{}, errors.Wrapf(err, "decode listCollections %s", dbName)
			}
			dbColls = append(dbColls, item)
		}
		curErr := cur.Err()
		cur.Close(ctx)
		if curErr != nil {
			return migrateCatalogReport{}, errors.Wrapf(curErr, "cursor listCollections %s", dbName)
		}
		sort.Slice(dbColls, func(i, j int) bool { return dbColls[i].Name < dbColls[j].Name })

		for _, item := range dbColls {
			ns := dbName + "." + item.Name
			if !shouldIncludeMigrateNS(ns, filter, cleanNS) {
				continue
			}
			collType := item.Type
			if collType == "" {
				collType = "collection"
			}
			info := migrateCollInfo{
				DB:         dbName,
				Collection: item.Name,
				NS:         ns,
				Type:       collType,
			}
			if collType != "view" {
				var stats bson.Raw
				statsErr := client.Database(dbName).RunCommand(ctx, bson.D{{Key: "collStats", Value: item.Name}}).Decode(&stats)
				if statsErr != nil {
					warnf("collStats %s failed: %v", ns, statsErr)
				} else {
					info.Docs = bsonInt64(stats.Lookup("count"))
					info.DataBytes = bsonInt64(stats.Lookup("size"))
					info.StorageBytes = bsonInt64(stats.Lookup("storageSize"))
					info.IndexBytes = bsonInt64(stats.Lookup("totalIndexSize"))
					info.IndexCount = int(bsonInt64(stats.Lookup("nindexes")))
				}
			}
			if spec, ok := shardedByNS[ns]; ok {
				info.Sharded = true
				info.ShardKey = formatShardKeyParts(spec.Key)
				info.ChunkCount = len(spec.Chunks)
				if len(spec.Chunks) > 0 {
					info.ShardChunks = map[string]int{}
					for _, ch := range spec.Chunks {
						info.ShardChunks[ch.Shard]++
					}
				}
			}
			colls = append(colls, info)
		}
	}

	return buildMigrateCatalogReport(colls, isSharded, meta, time.Now()), nil
}

func shouldIncludeMigrateNS(ns string, filter *logical.NsFilter, namespaces []string) bool {
	if isSystemShardedNS(ns) {
		return false
	}
	dbName, coll, ok := strings.Cut(ns, ".")
	if !ok {
		return false
	}
	// MongoShake checkpoint 集合不是用户业务数据，目标库盘点时忽略。
	if dbName == "mongoshake" && strings.HasPrefix(coll, "ckpt_") {
		return false
	}
	if !filter.IsDbMatched(dbName) {
		return false
	}
	matched, _ := filter.FilterTbV2(dbName, []string{coll})
	if len(matched) == 0 {
		return false
	}
	if len(namespaces) > 0 && !matchesNamespaceWhitelist(ns, namespaces) {
		return false
	}
	return true
}

func buildMigrateCatalogReport(
	colls []migrateCollInfo,
	isSharded bool,
	meta map[string]string,
	now time.Time,
) migrateCatalogReport {
	sort.Slice(colls, func(i, j int) bool { return colls[i].NS < colls[j].NS })
	report := migrateCatalogReport{
		GeneratedAt: now.Format(time.RFC3339),
		IsSharded:   isSharded,
		Meta:        meta,
		Collections: colls,
	}
	dbMap := map[string]*migrateDBSummary{}
	var dbOrder []string
	for _, c := range colls {
		dbSum, ok := dbMap[c.DB]
		if !ok {
			dbSum = &migrateDBSummary{DB: c.DB}
			dbMap[c.DB] = dbSum
			dbOrder = append(dbOrder, c.DB)
		}
		dbSum.Collections++
		dbSum.Docs += c.Docs
		dbSum.DataBytes += c.DataBytes
		dbSum.StorageBytes += c.StorageBytes
		dbSum.IndexBytes += c.IndexBytes
		dbSum.IndexCount += c.IndexCount
		if c.Sharded {
			dbSum.Sharded++
			report.ShardedCount++
		}
		report.TotalDocs += c.Docs
		report.TotalData += c.DataBytes
		report.TotalStorage += c.StorageBytes
		report.TotalIndex += c.IndexBytes
		report.TotalIndexes += c.IndexCount
	}
	sort.Strings(dbOrder)
	for _, name := range dbOrder {
		report.Databases = append(report.Databases, *dbMap[name])
	}
	report.DBCount = len(report.Databases)
	report.CollCount = len(report.Collections)
	return report
}

func formatMigrateCatalogLog(report migrateCatalogReport) string {
	var b strings.Builder
	b.WriteString("=== MongoDB Migration Catalog ===\n")
	b.WriteString(fmt.Sprintf("generated_at: %s\n", report.GeneratedAt))
	b.WriteString(fmt.Sprintf("source_sharded: %t\n", report.IsSharded))
	if len(report.Meta) > 0 {
		keys := make([]string, 0, len(report.Meta))
		for k := range report.Meta {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			b.WriteString(fmt.Sprintf("%s: %s\n", k, report.Meta[k]))
		}
	}
	b.WriteString(fmt.Sprintf(
		"summary: dbs=%d collections=%d sharded=%d docs=%d data=%s(%d) storage=%s(%d) index_size=%s(%d) indexes=%d\n",
		report.DBCount, report.CollCount, report.ShardedCount, report.TotalDocs,
		formatBytes(report.TotalData), report.TotalData,
		formatBytes(report.TotalStorage), report.TotalStorage,
		formatBytes(report.TotalIndex), report.TotalIndex,
		report.TotalIndexes,
	))
	b.WriteString("\n--- Databases ---\n")
	for _, db := range report.Databases {
		b.WriteString(fmt.Sprintf(
			"db=%s collections=%d sharded=%d docs=%d data=%s(%d) storage=%s(%d) indexes=%d\n",
			db.DB, db.Collections, db.Sharded, db.Docs,
			formatBytes(db.DataBytes), db.DataBytes,
			formatBytes(db.StorageBytes), db.StorageBytes,
			db.IndexCount,
		))
	}
	b.WriteString("\n--- Collections ---\n")
	for _, c := range report.Collections {
		line := fmt.Sprintf(
			"ns=%s type=%s docs=%d data=%s(%d) storage=%s(%d) index_size=%s(%d) indexes=%d sharded=%t",
			c.NS, c.Type, c.Docs,
			formatBytes(c.DataBytes), c.DataBytes,
			formatBytes(c.StorageBytes), c.StorageBytes,
			formatBytes(c.IndexBytes), c.IndexBytes,
			c.IndexCount, c.Sharded,
		)
		if c.Sharded {
			line += fmt.Sprintf(" key=%s chunks=%d dist=%s", c.ShardKey, c.ChunkCount, formatShardChunkDist(c.ShardChunks))
		}
		b.WriteString(line + "\n")
	}
	return b.String()
}

func (s *mongoMigrateLogJob) logCatalogSummary(report migrateCatalogReport, logFile string) {
	s.logInfo(
		"migrate catalog summary: dbs=%d collections=%d sharded=%d docs=%d data=%s storage=%s index_size=%s indexes=%d log_file=%s",
		report.DBCount, report.CollCount, report.ShardedCount, report.TotalDocs,
		formatBytes(report.TotalData), formatBytes(report.TotalStorage),
		formatBytes(report.TotalIndex), report.TotalIndexes, logFile,
	)
	for _, db := range report.Databases {
		s.logInfo(
			"migrate catalog db=%s collections=%d sharded=%d docs=%d data=%s storage=%s indexes=%d",
			db.DB, db.Collections, db.Sharded, db.Docs,
			formatBytes(db.DataBytes), formatBytes(db.StorageBytes), db.IndexCount,
		)
	}
	limit := len(report.Collections)
	if limit > catalogActuatorDetailCap {
		limit = catalogActuatorDetailCap
	}
	for i := 0; i < limit; i++ {
		c := report.Collections[i]
		if c.Sharded {
			s.logInfo(
				"migrate catalog coll=%s type=%s docs=%d data=%s indexes=%d sharded=true key=%s chunks=%d dist=%s",
				c.NS, c.Type, c.Docs, formatBytes(c.DataBytes), c.IndexCount,
				c.ShardKey, c.ChunkCount, formatShardChunkDist(c.ShardChunks),
			)
		} else {
			s.logInfo(
				"migrate catalog coll=%s type=%s docs=%d data=%s indexes=%d sharded=false",
				c.NS, c.Type, c.Docs, formatBytes(c.DataBytes), c.IndexCount,
			)
		}
	}
	if len(report.Collections) > catalogActuatorDetailCap {
		s.logInfo(
			"migrate catalog: %d more collections omitted from actuator log; see full list in %s",
			len(report.Collections)-catalogActuatorDetailCap, logFile,
		)
	}
}

type packedLogFile struct {
	LocalPath   string
	ArchiveName string
	Size        int64
}

// collectWorkDirLogFiles 收集执行机上的迁移运行日志；严禁包含 collector.conf 等含密码文件。
func collectWorkDirLogFiles(workDir string, extraFiles []string) []packedLogFile {
	seen := map[string]struct{}{}
	var out []packedLogFile
	add := func(localPath, archiveName string) {
		if filepath.Base(localPath) == "collector.conf" {
			return
		}
		clean := filepath.Clean(localPath)
		if _, dup := seen[clean]; dup {
			return
		}
		info, err := os.Stat(clean)
		if err != nil || info.IsDir() || info.Size() == 0 {
			return
		}
		seen[clean] = struct{}{}
		out = append(out, packedLogFile{LocalPath: clean, ArchiveName: archiveName, Size: info.Size()})
	}

	if strings.TrimSpace(workDir) != "" {
		logDir := filepath.Join(workDir, "logs")
		if entries, err := os.ReadDir(logDir); err == nil {
			names := make([]string, 0, len(entries))
			for _, entry := range entries {
				if entry.IsDir() {
					continue
				}
				if strings.HasPrefix(entry.Name(), "mongoshake.log") ||
					strings.HasPrefix(entry.Name(), "migrate-catalog-") {
					names = append(names, entry.Name())
				}
			}
			sort.Strings(names)
			for _, name := range names {
				add(filepath.Join(logDir, name), filepath.Join("logs", name))
			}
		}
		add(filepath.Join(workDir, "collector.stdout"), "collector.stdout")
		add(filepath.Join(workDir, "collector.start_ts"), "collector.start_ts")
	}
	for _, extra := range extraFiles {
		extra = strings.TrimSpace(extra)
		if extra == "" {
			continue
		}
		add(extra, filepath.Base(extra))
	}
	return out
}

func writeMigrateLogsTarGz(archivePath string, files []packedLogFile) (int64, error) {
	if err := os.MkdirAll(filepath.Dir(archivePath), 0750); err != nil {
		return 0, errors.Wrap(err, "mkdir archive dir")
	}
	outFile, err := os.OpenFile(archivePath, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, migrateLogFileDefaultPerm)
	if err != nil {
		return 0, errors.Wrap(err, "create migrate log archive")
	}
	defer outFile.Close()
	gz := gzip.NewWriter(outFile)
	defer gz.Close()
	tw := tar.NewWriter(gz)
	defer tw.Close()

	var totalRaw int64
	for _, item := range files {
		info, err := os.Stat(item.LocalPath)
		if err != nil {
			return 0, errors.Wrapf(err, "stat %s", item.LocalPath)
		}
		hdr := &tar.Header{
			Name:    item.ArchiveName,
			Mode:    0644,
			Size:    info.Size(),
			ModTime: info.ModTime(),
		}
		if err = tw.WriteHeader(hdr); err != nil {
			return 0, errors.Wrapf(err, "write tar header %s", item.ArchiveName)
		}
		src, err := os.Open(item.LocalPath)
		if err != nil {
			return 0, errors.Wrapf(err, "open %s", item.LocalPath)
		}
		n, copyErr := io.Copy(tw, src)
		src.Close()
		if copyErr != nil {
			return 0, errors.Wrapf(copyErr, "copy %s into archive", item.LocalPath)
		}
		totalRaw += n
	}
	if err = tw.Close(); err != nil {
		return 0, errors.Wrap(err, "close tar writer")
	}
	if err = gz.Close(); err != nil {
		return 0, errors.Wrap(err, "close gzip writer")
	}
	return totalRaw, nil
}

func bsonInt64(raw bson.RawValue) int64 {
	switch raw.Type {
	case bson.TypeInt32:
		return int64(raw.Int32())
	case bson.TypeInt64:
		return raw.Int64()
	case bson.TypeDouble:
		return int64(raw.Double())
	default:
		return 0
	}
}

func formatShardKeyParts(parts []shardKeyPart) string {
	elems := make([]string, 0, len(parts))
	for _, p := range parts {
		elems = append(elems, fmt.Sprintf("%s:%v", p.K, p.V))
	}
	return "{" + strings.Join(elems, ",") + "}"
}

func formatShardChunkDist(dist map[string]int) string {
	if len(dist) == 0 {
		return "{}"
	}
	keys := make([]string, 0, len(dist))
	for k := range dist {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool { return compareShardSetName(keys[i], keys[j]) < 0 })
	parts := make([]string, 0, len(keys))
	for _, k := range keys {
		parts = append(parts, fmt.Sprintf("%s:%d", k, dist[k]))
	}
	return "{" + strings.Join(parts, ",") + "}"
}

func formatBytes(n int64) string {
	const (
		kb = 1024
		mb = 1024 * kb
		gb = 1024 * mb
	)
	switch {
	case n >= gb:
		return fmt.Sprintf("%.2fGiB", float64(n)/float64(gb))
	case n >= mb:
		return fmt.Sprintf("%.2fMiB", float64(n)/float64(mb))
	case n >= kb:
		return fmt.Sprintf("%.2fKiB", float64(n)/float64(kb))
	default:
		return fmt.Sprintf("%dB", n)
	}
}
