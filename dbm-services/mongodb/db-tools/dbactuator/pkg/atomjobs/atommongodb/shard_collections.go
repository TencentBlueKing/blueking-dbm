package atommongodb

import (
	"compress/gzip"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"dbm-services/mongodb/db-tools/dbactuator/pkg/jobruntime"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/pkg/mymongo"
	"dbm-services/mongodb/db-tools/mongo-toolkit-go/toolkit/logical"

	"github.com/pkg/errors"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
)

const (
	shardCollOpExport = "export"
	shardCollOpApply  = "apply"
)

// shardCollectionsParam 从源集群或 configsvr 逻辑备份解析分片表及 chunk 分布，
// 再在目标 mongos 上执行 enableSharding + shardCollection + split + moveChunk。
// 不恢复 configsvr。
type shardCollectionsParam struct {
	IP            string `json:"ip"`
	Port          int    `json:"port"`
	AdminUsername string `json:"adminUsername"`
	AdminPassword string `json:"adminPassword"`
	Op            string `json:"op"`
	// CollectionsFile 是分片表清单。export 写这个文件，apply 读这个文件。
	CollectionsFile string `json:"collectionsFile"`
	// BackupFile 是 configsvr 的逻辑备份包。apply 时若设置，则从包里的 config.collections/chunks 解析，不读取 CollectionsFile。
	BackupFile string `json:"backupFile"`
	// NsFilter 按库表白/黑名单过滤；空则只跳过系统命名空间。
	NsFilter NsFilterArg `json:"nsFilter"`
	// Namespaces 可选精确库/表白名单（与 MongoShake filter.namespace.white 同语义，如 ["db1", "db2.c1"]）。
	Namespaces []string `json:"namespaces,omitempty"`
	// ShardMap 可选源 shard -> 目标 shard 显式映射；为空时按排序索引自动映射。
	ShardMap map[string]string `json:"shardMap,omitempty"`
}

type shardKeyPart struct {
	K string      `json:"k"`
	V interface{} `json:"v"`
}

// shardedChunkSpec 记录单个 chunk 的边界（Canonical Extended JSON 保真 BSON 类型）与所在源 shard。
type shardedChunkSpec struct {
	MinExtJSON string `json:"minExtJson"`
	MaxExtJSON string `json:"maxExtJson"`
	Shard      string `json:"shard"`
}

type shardedCollSpec struct {
	NS        string             `json:"ns"`
	Unique    bool               `json:"unique"`
	Key       []shardKeyPart     `json:"key"`
	Collation string             `json:"collation,omitempty"`
	Chunks    []shardedChunkSpec `json:"chunks,omitempty"`
}

type shardCollectionsJob struct {
	BaseJob
	param       *shardCollectionsParam
	mongoInst   *mymongo.MongoHost
	mongoClient *mongo.Client
}

// NewShardCollectionsJob 实例化
func NewShardCollectionsJob() jobruntime.JobRunner {
	return &shardCollectionsJob{}
}

func (s *shardCollectionsJob) Name() string {
	return "mongodb_shard_collections"
}

func (s *shardCollectionsJob) Param() string {
	raw, _ := json.MarshalIndent(shardCollectionsParam{}, "", "\t")
	return string(raw)
}

func (s *shardCollectionsJob) Init(runtime *jobruntime.JobGenericRuntime) error {
	s.runtime = runtime
	if err := json.Unmarshal([]byte(s.runtime.PayloadDecoded), &s.param); err != nil {
		return errors.Wrap(err, "payload json.Unmarshal failed")
	}
	if s.param.Op != shardCollOpExport && s.param.Op != shardCollOpApply {
		return errors.Errorf("op must be export or apply, got %s", s.param.Op)
	}
	if s.param.CollectionsFile == "" && s.param.BackupFile == "" {
		return errors.New("collectionsFile or backupFile is required")
	}
	s.mongoInst = mymongo.NewMongoHost(
		s.param.IP, fmt.Sprintf("%d", s.param.Port),
		"admin", s.param.AdminUsername, s.param.AdminPassword, "", s.param.IP)
	client, err := s.mongoInst.Connect()
	if err != nil {
		return errors.Wrap(err, "Connect")
	}
	s.mongoClient = client
	return nil
}

func (s *shardCollectionsJob) Run() error {
	switch s.param.Op {
	case shardCollOpExport:
		specs, err := listShardedCollections(s.mongoClient)
		if err != nil {
			return err
		}
		specs = filterShardedCollSpecs(specs, s.param.NsFilter)
		specs = filterShardedCollSpecsByNamespaces(specs, s.param.Namespaces)
		return writeShardedCollSpecs(s.param.CollectionsFile, specs)
	case shardCollOpApply:
		specs, err := s.loadSpecs()
		if err != nil {
			return err
		}
		specs = filterShardedCollSpecs(specs, s.param.NsFilter)
		specs = filterShardedCollSpecsByNamespaces(specs, s.param.Namespaces)
		return applyShardCollections(s.mongoClient, specs, s.param.ShardMap, s.runtime.Logger)
	default:
		return errors.Errorf("unknown op %s", s.param.Op)
	}
}

func (s *shardCollectionsJob) loadSpecs() ([]shardedCollSpec, error) {
	if s.param.BackupFile != "" {
		specs, err := specsFromConfigBackup(s.param.BackupFile)
		if err != nil {
			return nil, err
		}
		if s.param.CollectionsFile != "" {
			if err = writeShardedCollSpecs(s.param.CollectionsFile, specs); err != nil {
				return nil, err
			}
		}
		return specs, nil
	}
	return readShardedCollSpecs(s.param.CollectionsFile)
}

func listShardedCollections(client *mongo.Client) ([]shardedCollSpec, error) {
	ctx := context.Background()
	cursor, err := client.Database("config").Collection("collections").Find(ctx, bson.D{})
	if err != nil {
		return nil, errors.Wrap(err, "find config.collections")
	}
	defer cursor.Close(ctx)
	var specs []shardedCollSpec
	uuidToNS := map[string]string{}
	for cursor.Next(ctx) {
		var raw bson.Raw
		if err = cursor.Decode(&raw); err != nil {
			return nil, errors.Wrap(err, "decode config.collections")
		}
		spec, uuidKey, ok, err := specFromRawWithUUID(raw)
		if err != nil {
			return nil, err
		}
		if ok {
			specs = append(specs, spec)
			if uuidKey != "" {
				uuidToNS[uuidKey] = spec.NS
			}
		}
	}
	if err = cursor.Err(); err != nil {
		return nil, errors.Wrap(err, "cursor config.collections")
	}
	chunksByNS, err := listChunksByNS(client, uuidToNS)
	if err != nil {
		return nil, err
	}
	attachChunksToSpecs(specs, chunksByNS)
	return specs, nil
}

func listChunksByNS(client *mongo.Client, uuidToNS map[string]string) (map[string][]shardedChunkSpec, error) {
	ctx := context.Background()
	cursor, err := client.Database("config").Collection("chunks").Find(ctx, bson.D{})
	if err != nil {
		return nil, errors.Wrap(err, "find config.chunks")
	}
	defer cursor.Close(ctx)
	byNS := map[string][]shardedChunkSpec{}
	for cursor.Next(ctx) {
		var raw bson.Raw
		if err = cursor.Decode(&raw); err != nil {
			return nil, errors.Wrap(err, "decode config.chunks")
		}
		ns, chunk, ok, err := chunkFromRaw(raw, uuidToNS)
		if err != nil {
			return nil, err
		}
		if ok {
			byNS[ns] = append(byNS[ns], chunk)
		}
	}
	if err = cursor.Err(); err != nil {
		return nil, errors.Wrap(err, "cursor config.chunks")
	}
	return byNS, nil
}

func specsFromConfigBackup(backupFile string) ([]shardedCollSpec, error) {
	dstDir, err := logical.UntarFile(backupFile)
	if err != nil {
		return nil, errors.Wrap(err, "untar config backup")
	}
	defer os.RemoveAll(dstDir)
	cfgDir := configDumpDir(dstDir)
	bsonPath, err := findConfigBSON(cfgDir, "collections")
	if err != nil {
		return nil, err
	}
	specs, uuidToNS, err := parseCollectionsBSONWithUUID(bsonPath)
	if err != nil {
		return nil, err
	}
	if chunksPath, err := findConfigBSON(cfgDir, "chunks"); err == nil {
		chunksByNS, err := parseChunksBSON(chunksPath, uuidToNS)
		if err != nil {
			return nil, err
		}
		attachChunksToSpecs(specs, chunksByNS)
	}
	return specs, nil
}

func configDumpDir(extracted string) string {
	withDump := filepath.Join(extracted, "dump", "config")
	if _, err := os.Stat(withDump); err == nil {
		return withDump
	}
	return filepath.Join(extracted, "config")
}

func findConfigBSON(dir, base string) (string, error) {
	for _, name := range []string{base + ".bson", base + ".bson.gz"} {
		path := filepath.Join(dir, name)
		if _, err := os.Stat(path); err == nil {
			return path, nil
		}
	}
	return "", errors.Errorf("config/%s.bson not found under %s", base, dir)
}

func readBSONDocuments(path string) ([]bson.Raw, error) {
	file, err := os.Open(path)
	if err != nil {
		return nil, errors.Wrapf(err, "open %s", filepath.Base(path))
	}
	defer file.Close()
	var reader io.Reader = file
	if strings.HasSuffix(path, ".gz") {
		gz, err := gzip.NewReader(file)
		if err != nil {
			return nil, errors.Wrapf(err, "gzip %s", filepath.Base(path))
		}
		defer gz.Close()
		reader = gz
	}
	data, err := io.ReadAll(reader)
	if err != nil {
		return nil, errors.Wrapf(err, "read %s", filepath.Base(path))
	}
	var docs []bson.Raw
	for len(data) > 0 {
		raw := bson.Raw(data)
		if err = raw.Validate(); err != nil {
			return nil, errors.Wrapf(err, "invalid bson in %s", filepath.Base(path))
		}
		size := int(raw[0]) | int(raw[1])<<8 | int(raw[2])<<16 | int(raw[3])<<24
		if size <= 0 || size > len(data) {
			return nil, errors.Errorf("bad bson document size %d in %s", size, filepath.Base(path))
		}
		docs = append(docs, raw[:size])
		data = data[size:]
	}
	return docs, nil
}

func parseCollectionsBSON(path string) ([]shardedCollSpec, error) {
	specs, _, err := parseCollectionsBSONWithUUID(path)
	return specs, err
}

func parseCollectionsBSONWithUUID(path string) ([]shardedCollSpec, map[string]string, error) {
	docs, err := readBSONDocuments(path)
	if err != nil {
		return nil, nil, err
	}
	var specs []shardedCollSpec
	uuidToNS := map[string]string{}
	for _, raw := range docs {
		spec, uuidKey, ok, err := specFromRawWithUUID(raw)
		if err != nil {
			return nil, nil, err
		}
		if ok {
			specs = append(specs, spec)
			if uuidKey != "" {
				uuidToNS[uuidKey] = spec.NS
			}
		}
	}
	return specs, uuidToNS, nil
}

func parseChunksBSON(path string, uuidToNS map[string]string) (map[string][]shardedChunkSpec, error) {
	docs, err := readBSONDocuments(path)
	if err != nil {
		return nil, err
	}
	byNS := map[string][]shardedChunkSpec{}
	for _, raw := range docs {
		ns, chunk, ok, err := chunkFromRaw(raw, uuidToNS)
		if err != nil {
			return nil, err
		}
		if ok {
			byNS[ns] = append(byNS[ns], chunk)
		}
	}
	return byNS, nil
}

func attachChunksToSpecs(specs []shardedCollSpec, chunksByNS map[string][]shardedChunkSpec) {
	for i := range specs {
		chunks := chunksByNS[specs[i].NS]
		if len(chunks) == 0 {
			continue
		}
		sort.Slice(chunks, func(a, b int) bool {
			if chunks[a].MinExtJSON != chunks[b].MinExtJSON {
				return chunks[a].MinExtJSON < chunks[b].MinExtJSON
			}
			return chunks[a].Shard < chunks[b].Shard
		})
		specs[i].Chunks = chunks
	}
}

func isSystemShardedNS(ns string) bool {
	dbName, coll, ok := strings.Cut(ns, ".")
	if !ok {
		return true
	}
	if mymongo.IsSysDb(dbName) {
		return true
	}
	if strings.HasPrefix(coll, "system.") {
		return true
	}
	return false
}

func filterShardedCollSpecs(specs []shardedCollSpec, nsFilter NsFilterArg) []shardedCollSpec {
	filter := logical.NewNsFilter(nsFilter.DbList, nsFilter.IgnoreDbList, nsFilter.ColList, nsFilter.IgnoreColList)
	out := make([]shardedCollSpec, 0, len(specs))
	for _, spec := range specs {
		if isSystemShardedNS(spec.NS) {
			continue
		}
		dbName, coll, ok := strings.Cut(spec.NS, ".")
		if !ok {
			continue
		}
		if !filter.IsDbMatched(dbName) {
			continue
		}
		matched, _ := filter.FilterTbV2(dbName, []string{coll})
		if len(matched) == 0 {
			continue
		}
		out = append(out, spec)
	}
	return out
}

func filterShardedCollSpecsByNamespaces(specs []shardedCollSpec, namespaces []string) []shardedCollSpec {
	var clean []string
	for _, ns := range namespaces {
		if trimmed := strings.TrimSpace(ns); trimmed != "" {
			clean = append(clean, trimmed)
		}
	}
	if len(clean) == 0 {
		return specs
	}
	out := make([]shardedCollSpec, 0, len(specs))
	for _, spec := range specs {
		if matchesNamespaceWhitelist(spec.NS, clean) {
			out = append(out, spec)
		}
	}
	return out
}

func matchesNamespaceWhitelist(ns string, whitelist []string) bool {
	for _, item := range whitelist {
		if strings.Contains(item, ".") {
			if ns == item {
				return true
			}
		} else if strings.HasPrefix(ns, item+".") {
			return true
		}
	}
	return false
}

func specFromRaw(raw bson.Raw) (shardedCollSpec, bool, error) {
	spec, _, ok, err := specFromRawWithUUID(raw)
	return spec, ok, err
}

func specFromRawWithUUID(raw bson.Raw) (shardedCollSpec, string, bool, error) {
	var doc struct {
		ID        string           `bson:"_id"`
		UUID      primitive.Binary `bson:"uuid"`
		Key       bson.D           `bson:"key"`
		Unique    bool             `bson:"unique"`
		Dropped   bool             `bson:"dropped"`
		Collation bson.Raw         `bson:"defaultCollation"`
	}
	if err := bson.Unmarshal(raw, &doc); err != nil {
		return shardedCollSpec{}, "", false, errors.Wrap(err, "unmarshal config.collections")
	}
	if doc.Dropped || !strings.Contains(doc.ID, ".") || len(doc.Key) == 0 {
		return shardedCollSpec{}, "", false, nil
	}
	if isSystemShardedNS(doc.ID) {
		return shardedCollSpec{}, "", false, nil
	}
	spec := shardedCollSpec{NS: doc.ID, Unique: doc.Unique}
	for _, elem := range doc.Key {
		spec.Key = append(spec.Key, shardKeyPart{K: elem.Key, V: normalizeKeyValue(elem.Value)})
	}
	if len(doc.Collation) > 0 && !isSimpleCollation(doc.Collation) {
		ext, err := bson.MarshalExtJSON(doc.Collation, false, false)
		if err != nil {
			return shardedCollSpec{}, "", false, errors.Wrap(err, "marshal collation")
		}
		spec.Collation = string(ext)
	}
	return spec, binaryUUIDKey(doc.UUID), true, nil
}

func binaryUUIDKey(bin primitive.Binary) string {
	if len(bin.Data) == 0 {
		return ""
	}
	return hex.EncodeToString(bin.Data)
}

// chunkFromRaw 解析 config.chunks 单条记录，兼容 MongoDB 4.x (ns) 与 5.0+ (uuid)。
func chunkFromRaw(raw bson.Raw, uuidToNS map[string]string) (string, shardedChunkSpec, bool, error) {
	var doc struct {
		NS    string           `bson:"ns"`
		UUID  primitive.Binary `bson:"uuid"`
		Min   bson.Raw         `bson:"min"`
		Max   bson.Raw         `bson:"max"`
		Shard string           `bson:"shard"`
	}
	if err := bson.Unmarshal(raw, &doc); err != nil {
		return "", shardedChunkSpec{}, false, errors.Wrap(err, "unmarshal config.chunks")
	}
	ns := doc.NS
	if ns == "" {
		ns = uuidToNS[binaryUUIDKey(doc.UUID)]
	}
	if ns == "" || isSystemShardedNS(ns) || len(doc.Min) == 0 || len(doc.Max) == 0 || doc.Shard == "" {
		return "", shardedChunkSpec{}, false, nil
	}
	minExt, err := bson.MarshalExtJSON(doc.Min, true, false)
	if err != nil {
		return "", shardedChunkSpec{}, false, errors.Wrapf(err, "marshal chunk min for %s", ns)
	}
	maxExt, err := bson.MarshalExtJSON(doc.Max, true, false)
	if err != nil {
		return "", shardedChunkSpec{}, false, errors.Wrapf(err, "marshal chunk max for %s", ns)
	}
	return ns, shardedChunkSpec{
		MinExtJSON: string(minExt),
		MaxExtJSON: string(maxExt),
		Shard:      doc.Shard,
	}, true, nil
}

func isSimpleCollation(raw bson.Raw) bool {
	locale, ok := raw.Lookup("locale").StringValueOK()
	return ok && locale == "simple"
}

func normalizeKeyValue(v interface{}) interface{} {
	switch n := v.(type) {
	case int32:
		return int(n)
	case int64:
		return int(n)
	case float64:
		return int(n)
	default:
		return v
	}
}

func writeShardedCollSpecs(path string, specs []shardedCollSpec) error {
	if specs == nil {
		specs = []shardedCollSpec{}
	}
	raw, err := json.MarshalIndent(specs, "", "  ")
	if err != nil {
		return errors.Wrap(err, "marshal sharded collections")
	}
	if err = os.MkdirAll(filepath.Dir(path), 0750); err != nil {
		return errors.Wrap(err, "mkdir collections file dir")
	}
	return os.WriteFile(path, raw, 0644)
}

func readShardedCollSpecs(path string) ([]shardedCollSpec, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, errors.Wrap(err, "read sharded collections")
	}
	var specs []shardedCollSpec
	if err = json.Unmarshal(raw, &specs); err != nil {
		return nil, errors.Wrap(err, "unmarshal sharded collections")
	}
	return specs, nil
}

type shardCollLogger interface {
	Info(format string, args ...interface{})
}

func applyShardCollections(
	client *mongo.Client,
	specs []shardedCollSpec,
	explicitShardMap map[string]string,
	log shardCollLogger,
) error {
	dstShards, err := listTargetShards(client)
	if err != nil {
		return err
	}
	shardMap := buildTargetShardMap(specs, dstShards, explicitShardMap)
	if len(shardMap) > 0 {
		log.Info("shard chunk mapping src->dst: %v", shardMap)
	}
	enabled := map[string]bool{}
	for _, spec := range specs {
		dbName := spec.NS[:strings.Index(spec.NS, ".")]
		if !enabled[dbName] {
			if err := enableSharding(client, dbName); err != nil {
				return errors.Wrapf(err, "enableSharding %s", dbName)
			}
			enabled[dbName] = true
			log.Info("enableSharding %s", dbName)
		}
		if err := shardCollection(client, spec); err != nil {
			return errors.Wrapf(err, "shardCollection %s", spec.NS)
		}
		log.Info("shardCollection %s key=%v chunks=%d", spec.NS, spec.Key, len(spec.Chunks))
		if len(spec.Chunks) > 0 && len(dstShards) > 0 {
			if err := applySpecChunks(client, spec, dstShards, shardMap, log); err != nil {
				return errors.Wrapf(err, "apply chunks %s", spec.NS)
			}
		}
	}
	log.Info("shardCollection done, count=%d", len(specs))
	return nil
}

func listTargetShards(client *mongo.Client) ([]string, error) {
	ctx := context.Background()
	cursor, err := client.Database("config").Collection("shards").Find(ctx, bson.D{})
	if err != nil {
		return nil, errors.Wrap(err, "find config.shards")
	}
	defer cursor.Close(ctx)
	var shards []string
	for cursor.Next(ctx) {
		var row struct {
			ID string `bson:"_id"`
		}
		if err = cursor.Decode(&row); err != nil {
			return nil, errors.Wrap(err, "decode config.shards")
		}
		if row.ID != "" {
			shards = append(shards, row.ID)
		}
	}
	if err = cursor.Err(); err != nil {
		return nil, errors.Wrap(err, "cursor config.shards")
	}
	sort.Slice(shards, func(i, j int) bool {
		return compareShardSetName(shards[i], shards[j]) < 0
	})
	return shards, nil
}

// buildTargetShardMap 将源 chunk 所在 shard 映射到目标 shard：
// 优先采用 explicit，否则按源/目标 shard 数字后缀自然排序后按位取模映射（同分片数时 1:1 对齐）。
func buildTargetShardMap(
	specs []shardedCollSpec,
	dstShards []string,
	explicit map[string]string,
) map[string]string {
	if len(dstShards) == 0 {
		return nil
	}
	dstSet := make(map[string]struct{}, len(dstShards))
	for _, s := range dstShards {
		dstSet[s] = struct{}{}
	}
	srcSet := map[string]struct{}{}
	for _, spec := range specs {
		for _, ch := range spec.Chunks {
			if ch.Shard != "" {
				srcSet[ch.Shard] = struct{}{}
			}
		}
	}
	srcShards := make([]string, 0, len(srcSet))
	for s := range srcSet {
		srcShards = append(srcShards, s)
	}
	sort.Slice(srcShards, func(i, j int) bool {
		return compareShardSetName(srcShards[i], srcShards[j]) < 0
	})
	sortedDst := append([]string(nil), dstShards...)
	sort.Slice(sortedDst, func(i, j int) bool {
		return compareShardSetName(sortedDst[i], sortedDst[j]) < 0
	})

	mapping := make(map[string]string, len(srcShards))
	for idx, src := range srcShards {
		if dst, ok := explicit[src]; ok {
			if _, valid := dstSet[dst]; valid {
				mapping[src] = dst
				continue
			}
		}
		mapping[src] = sortedDst[idx%len(sortedDst)]
	}
	return mapping
}

func applySpecChunks(
	client *mongo.Client,
	spec shardedCollSpec,
	dstShards []string,
	shardMap map[string]string,
	log shardCollLogger,
) error {
	existing, err := listTargetCollectionChunks(client, spec.NS)
	if err != nil {
		return err
	}
	existingMins := make(map[string]struct{}, len(existing))
	for _, ch := range existing {
		existingMins[ch.MinExtJSON] = struct{}{}
	}
	splits := 0
	for _, ch := range spec.Chunks {
		if _, ok := existingMins[ch.MinExtJSON]; ok {
			continue
		}
		minDoc, err := unmarshalExtJSOND(ch.MinExtJSON)
		if err != nil {
			return errors.Wrapf(err, "decode chunk min %s", ch.MinExtJSON)
		}
		if isAllMinKey(minDoc) {
			continue
		}
		var out bson.M
		cmd := bson.D{
			{Key: "split", Value: spec.NS},
			{Key: "middle", Value: minDoc},
		}
		if err := mymongo.RunAdminCommandD(client, cmd, 120, &out); err != nil {
			return errors.Wrapf(err, "split %s at %s", spec.NS, ch.MinExtJSON)
		}
		existingMins[ch.MinExtJSON] = struct{}{}
		splits++
	}
	if len(dstShards) <= 1 {
		log.Info("chunks %s splits=%d moves=0 (single target shard)", spec.NS, splits)
		return nil
	}
	srcShardByMin := make(map[string]string, len(spec.Chunks))
	for _, ch := range spec.Chunks {
		srcShardByMin[ch.MinExtJSON] = ch.Shard
	}
	targetChunks, err := listTargetCollectionChunks(client, spec.NS)
	if err != nil {
		return err
	}
	moves := 0
	for _, tc := range targetChunks {
		srcShard, ok := srcShardByMin[tc.MinExtJSON]
		if !ok {
			continue
		}
		dstShard := shardMap[srcShard]
		if dstShard == "" || tc.Shard == dstShard {
			continue
		}
		minDoc, err := unmarshalExtJSOND(tc.MinExtJSON)
		if err != nil {
			return errors.Wrapf(err, "decode moveChunk min %s", tc.MinExtJSON)
		}
		maxDoc, err := unmarshalExtJSOND(tc.MaxExtJSON)
		if err != nil {
			return errors.Wrapf(err, "decode moveChunk max %s", tc.MaxExtJSON)
		}
		var out bson.M
		cmd := bson.D{
			{Key: "moveChunk", Value: spec.NS},
			{Key: "bounds", Value: bson.A{minDoc, maxDoc}},
			{Key: "to", Value: dstShard},
			{Key: "_waitForDelete", Value: false},
		}
		if err := mymongo.RunAdminCommandD(client, cmd, 300, &out); err != nil {
			return errors.Wrapf(err, "moveChunk %s bounds=[%s,%s] to=%s", spec.NS, tc.MinExtJSON, tc.MaxExtJSON, dstShard)
		}
		moves++
	}
	log.Info("chunks %s splits=%d moves=%d target_chunks=%d", spec.NS, splits, moves, len(targetChunks))
	return nil
}

func listTargetCollectionChunks(client *mongo.Client, ns string) ([]shardedChunkSpec, error) {
	ctx := context.Background()
	var collDoc struct {
		UUID primitive.Binary `bson:"uuid"`
	}
	err := client.Database("config").Collection("collections").FindOne(
		ctx,
		bson.D{{Key: "_id", Value: ns}, {Key: "dropped", Value: bson.D{{Key: "$ne", Value: true}}}},
	).Decode(&collDoc)
	if err != nil {
		return nil, errors.Wrapf(err, "find target config.collections %s", ns)
	}
	uuidToNS := map[string]string{}
	filter := bson.D{{Key: "ns", Value: ns}}
	if len(collDoc.UUID.Data) > 0 {
		uuidToNS[binaryUUIDKey(collDoc.UUID)] = ns
		filter = bson.D{{Key: "$or", Value: bson.A{
			bson.D{{Key: "uuid", Value: collDoc.UUID}},
			bson.D{{Key: "ns", Value: ns}},
		}}}
	}
	cursor, err := client.Database("config").Collection("chunks").Find(ctx, filter)
	if err != nil {
		return nil, errors.Wrapf(err, "find target config.chunks %s", ns)
	}
	defer cursor.Close(ctx)
	var out []shardedChunkSpec
	for cursor.Next(ctx) {
		var raw bson.Raw
		if err = cursor.Decode(&raw); err != nil {
			return nil, errors.Wrapf(err, "decode target config.chunks %s", ns)
		}
		_, ch, ok, err := chunkFromRaw(raw, uuidToNS)
		if err != nil {
			return nil, err
		}
		if ok {
			out = append(out, ch)
		}
	}
	if err = cursor.Err(); err != nil {
		return nil, errors.Wrapf(err, "cursor target config.chunks %s", ns)
	}
	return out, nil
}

func unmarshalExtJSOND(ext string) (bson.D, error) {
	var doc bson.D
	if err := bson.UnmarshalExtJSON([]byte(ext), true, &doc); err != nil {
		return nil, err
	}
	return doc, nil
}

func isAllMinKey(doc bson.D) bool {
	if len(doc) == 0 {
		return false
	}
	for _, elem := range doc {
		if _, ok := elem.Value.(primitive.MinKey); !ok {
			return false
		}
	}
	return true
}

func hasHashedShardKey(parts []shardKeyPart) bool {
	for _, part := range parts {
		if s, ok := part.V.(string); ok && s == "hashed" {
			return true
		}
	}
	return false
}

func enableSharding(client *mongo.Client, dbName string) error {
	var out bson.M
	err := mymongo.RunAdminCommandD(client, bson.D{{Key: "enableSharding", Value: dbName}}, 120, &out)
	if err == nil {
		return nil
	}
	msg := err.Error()
	if strings.Contains(msg, "already enabled") {
		return nil
	}
	return err
}

// shardCollection 对同一 key/unique 已分片的表视为成功，便于失败后重试。
// spec.Collation 是源表的默认排序规则：先按它建表，shardCollection 的 collation 参数只能是 simple。
func shardCollection(client *mongo.Client, spec shardedCollSpec) error {
	key := shardKeyD(spec)
	cmd := bson.D{
		{Key: "shardCollection", Value: spec.NS},
		{Key: "key", Value: key},
		{Key: "unique", Value: spec.Unique},
	}
	// hashed 分片键且携带源端 chunk 布局时，先建单 chunk 再按源端边界精确 split + moveChunk。
	withInitialChunks := hasHashedShardKey(spec.Key) && len(spec.Chunks) > 0
	if withInitialChunks {
		cmd = append(cmd, bson.E{Key: "numInitialChunks", Value: int32(1)})
	}
	if spec.Collation != "" {
		if err := createCollectionWithCollation(client, spec); err != nil {
			return err
		}
		cmd = append(cmd, bson.E{Key: "collation", Value: bson.D{{Key: "locale", Value: "simple"}}})
	}
	var out bson.M
	err := mymongo.RunAdminCommandD(client, cmd, 600, &out)
	if err == nil {
		return nil
	}
	same, checkErr := alreadyShardedSame(client, spec.NS, key, spec.Unique)
	if checkErr == nil && same {
		return nil
	}
	if withInitialChunks {
		// 兼容不支持 numInitialChunks 的旧版本或特殊场景：回退不带该参数重试。
		fallback := make(bson.D, 0, len(cmd)-1)
		for _, elem := range cmd {
			if elem.Key != "numInitialChunks" {
				fallback = append(fallback, elem)
			}
		}
		if fallbackErr := mymongo.RunAdminCommandD(client, fallback, 600, &out); fallbackErr == nil {
			return nil
		}
	}
	return err
}

func shardKeyD(spec shardedCollSpec) bson.D {
	key := bson.D{}
	for _, part := range spec.Key {
		key = append(key, bson.E{Key: part.K, Value: jsonNumberToBSON(part.V)})
	}
	return key
}

func createCollectionWithCollation(client *mongo.Client, spec shardedCollSpec) error {
	var collation bson.Raw
	if err := bson.UnmarshalExtJSON([]byte(spec.Collation), false, &collation); err != nil {
		return errors.Wrap(err, "unmarshal collation")
	}
	dbName, coll, _ := strings.Cut(spec.NS, ".")
	cmd := bson.D{{Key: "create", Value: coll}, {Key: "collation", Value: collation}}
	err := client.Database(dbName).RunCommand(context.Background(), cmd).Err()
	var cmdErr mongo.CommandError
	if errors.As(err, &cmdErr) && cmdErr.Code == 48 { // NamespaceExists
		return nil
	}
	return errors.Wrapf(err, "create %s with collation", spec.NS)
}

// alreadyShardedSame 查 config.collections，判断 ns 是否已按同样的 key/unique 分片。
func alreadyShardedSame(client *mongo.Client, ns string, key bson.D, unique bool) (bool, error) {
	var doc struct {
		Key    bson.D `bson:"key"`
		Unique bool   `bson:"unique"`
	}
	filter := bson.D{{Key: "_id", Value: ns}, {Key: "dropped", Value: bson.D{{Key: "$ne", Value: true}}}}
	err := client.Database("config").Collection("collections").FindOne(context.Background(), filter).Decode(&doc)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return sameShardKey(doc.Key, key) && doc.Unique == unique, nil
}

func sameShardKey(a, b bson.D) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i].Key != b[i].Key || fmt.Sprint(normalizeKeyValue(a[i].Value)) != fmt.Sprint(normalizeKeyValue(b[i].Value)) {
			return false
		}
	}
	return true
}

func jsonNumberToBSON(v interface{}) interface{} {
	switch n := v.(type) {
	case float64:
		if n == float64(int32(n)) {
			return int32(n)
		}
		return n
	case int:
		return int32(n)
	default:
		return v
	}
}
