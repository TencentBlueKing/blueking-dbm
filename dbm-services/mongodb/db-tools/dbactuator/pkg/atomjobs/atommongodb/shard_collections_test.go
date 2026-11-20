package atommongodb

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
)

func TestFilterShardedCollSpecsSkipsSystemAndNsFilter(t *testing.T) {
	specs := []shardedCollSpec{
		{NS: "config.system.sessions", Key: []shardKeyPart{{K: "_id", V: 1}}},
		{NS: "admin.system.users", Key: []shardKeyPart{{K: "_id", V: 1}}},
		{NS: "app.orders", Key: []shardKeyPart{{K: "uid", V: "hashed"}}},
		{NS: "logs.events", Key: []shardKeyPart{{K: "_id", V: 1}}},
		{NS: "app.system.profile", Key: []shardKeyPart{{K: "_id", V: 1}}},
	}
	filtered := filterShardedCollSpecs(specs, NsFilterArg{
		DbList:       []string{"app*"},
		IgnoreDbList: []string{"admin", "config", "local"},
		ColList:      []string{"*"},
	})
	if len(filtered) != 1 || filtered[0].NS != "app.orders" {
		t.Fatalf("filtered=%+v", filtered)
	}
}

func TestParseCollectionsBSONSkipsDropped(t *testing.T) {
	live, err := bson.Marshal(bson.D{
		{Key: "_id", Value: "app.orders"},
		{Key: "key", Value: bson.D{{Key: "uid", Value: "hashed"}, {Key: "ts", Value: int32(1)}}},
		{Key: "unique", Value: false},
		{Key: "dropped", Value: false},
	})
	if err != nil {
		t.Fatal(err)
	}
	dropped, err := bson.Marshal(bson.D{
		{Key: "_id", Value: "app.gone"},
		{Key: "key", Value: bson.D{{Key: "_id", Value: int32(1)}}},
		{Key: "dropped", Value: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "collections.bson")
	if err = os.WriteFile(path, append(live, dropped...), 0644); err != nil {
		t.Fatal(err)
	}
	specs, err := parseCollectionsBSON(path)
	if err != nil {
		t.Fatal(err)
	}
	if len(specs) != 1 {
		t.Fatalf("specs=%+v", specs)
	}
	if specs[0].NS != "app.orders" || len(specs[0].Key) != 2 {
		t.Fatalf("spec=%+v", specs[0])
	}
	if specs[0].Key[0].K != "uid" || specs[0].Key[0].V != "hashed" {
		t.Fatalf("key0=%+v", specs[0].Key[0])
	}
	if specs[0].Key[1].K != "ts" || specs[0].Key[1].V != 1 {
		t.Fatalf("key1=%+v", specs[0].Key[1])
	}
	if jsonNumberToBSON(float64(1)) != int32(1) {
		t.Fatalf("json number=%T", jsonNumberToBSON(float64(1)))
	}
	if jsonNumberToBSON("hashed") != "hashed" {
		t.Fatal("hashed key changed")
	}
}

func TestSpecFromRawReadsDefaultCollation(t *testing.T) {
	raw, _ := bson.Marshal(bson.D{
		{Key: "_id", Value: "db1.c1"},
		{Key: "key", Value: bson.D{{Key: "a", Value: int32(1)}}},
		{Key: "defaultCollation", Value: bson.D{{Key: "locale", Value: "zh"}}},
	})
	spec, ok, err := specFromRaw(raw)
	if err != nil || !ok {
		t.Fatalf("specFromRaw failed ok=%t err=%v", ok, err)
	}
	if !strings.Contains(spec.Collation, `"zh"`) {
		t.Fatalf("expected default collation, got %q", spec.Collation)
	}
	raw, _ = bson.Marshal(bson.D{
		{Key: "_id", Value: "db1.c2"},
		{Key: "key", Value: bson.D{{Key: "a", Value: int32(1)}}},
		{Key: "defaultCollation", Value: bson.D{{Key: "locale", Value: "simple"}}},
	})
	if spec, _, _ = specFromRaw(raw); spec.Collation != "" {
		t.Fatalf("simple collation should be dropped, got %q", spec.Collation)
	}
}

func TestSameShardKey(t *testing.T) {
	a := bson.D{{Key: "a", Value: float64(1)}, {Key: "b", Value: "hashed"}}
	b := bson.D{{Key: "a", Value: int32(1)}, {Key: "b", Value: "hashed"}}
	if !sameShardKey(a, b) {
		t.Fatal("expected same shard key")
	}
	if sameShardKey(a, bson.D{{Key: "b", Value: "hashed"}, {Key: "a", Value: int32(1)}}) {
		t.Fatal("key order matters")
	}
}

func TestParseChunksBSONMatchesBothUUIDAndLegacyNS(t *testing.T) {
	uid := primitive.Binary{Subtype: 4, Data: []byte{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16}}
	coll50, _ := bson.Marshal(bson.D{
		{Key: "_id", Value: "pr21833.items"},
		{Key: "uuid", Value: uid},
		{Key: "key", Value: bson.D{{Key: "tenant", Value: int32(1)}}},
		{Key: "dropped", Value: false},
	})
	coll44, _ := bson.Marshal(bson.D{
		{Key: "_id", Value: "pr21833.audit"},
		{Key: "key", Value: bson.D{{Key: "tenant", Value: int32(1)}}},
		{Key: "dropped", Value: false},
	})
	dir := t.TempDir()
	collsPath := filepath.Join(dir, "collections.bson")
	if err := os.WriteFile(collsPath, append(coll50, coll44...), 0644); err != nil {
		t.Fatal(err)
	}
	specs, uuidToNS, err := parseCollectionsBSONWithUUID(collsPath)
	if err != nil || len(specs) != 2 {
		t.Fatalf("specs=%+v err=%v", specs, err)
	}

	// MongoDB 5.0+ chunks keyed by uuid
	ch1, _ := bson.Marshal(bson.D{
		{Key: "uuid", Value: uid},
		{Key: "min", Value: bson.D{{Key: "tenant", Value: primitive.MinKey{}}}},
		{Key: "max", Value: bson.D{{Key: "tenant", Value: "t5"}}},
		{Key: "shard", Value: "src-s1"},
	})
	ch2, _ := bson.Marshal(bson.D{
		{Key: "uuid", Value: uid},
		{Key: "min", Value: bson.D{{Key: "tenant", Value: "t5"}}},
		{Key: "max", Value: bson.D{{Key: "tenant", Value: primitive.MaxKey{}}}},
		{Key: "shard", Value: "src-s2"},
	})
	// MongoDB 4.x chunk keyed by ns
	ch3, _ := bson.Marshal(bson.D{
		{Key: "ns", Value: "pr21833.audit"},
		{Key: "min", Value: bson.D{{Key: "tenant", Value: primitive.MinKey{}}}},
		{Key: "max", Value: bson.D{{Key: "tenant", Value: primitive.MaxKey{}}}},
		{Key: "shard", Value: "src-s1"},
	})
	chunksPath := filepath.Join(dir, "chunks.bson")
	rawChunks := append(append(ch1, ch2...), ch3...)
	if err := os.WriteFile(chunksPath, rawChunks, 0644); err != nil {
		t.Fatal(err)
	}
	byNS, err := parseChunksBSON(chunksPath, uuidToNS)
	if err != nil {
		t.Fatal(err)
	}
	attachChunksToSpecs(specs, byNS)
	if len(specs[0].Chunks) != 2 || len(specs[1].Chunks) != 1 {
		t.Fatalf("unexpected attached chunks: %+v", specs)
	}
	// Verify ExtJSON round-trip preserves MinKey and concrete string boundary.
	minKeyCount, splitCount := 0, 0
	for _, ch := range specs[0].Chunks {
		doc, err := unmarshalExtJSOND(ch.MinExtJSON)
		if err != nil {
			t.Fatalf("unmarshal min %q failed: %v", ch.MinExtJSON, err)
		}
		if isAllMinKey(doc) {
			minKeyCount++
		} else {
			splitCount++
			if doc[0].Key != "tenant" || doc[0].Value != "t5" {
				t.Fatalf("unexpected split boundary %+v", doc)
			}
		}
	}
	if minKeyCount != 1 || splitCount != 1 {
		t.Fatalf("expected 1 MinKey + 1 split boundary, got %d / %d", minKeyCount, splitCount)
	}
}

func TestBuildTargetShardMap(t *testing.T) {
	specs := []shardedCollSpec{
		{
			NS: "db1.c1",
			Chunks: []shardedChunkSpec{
				{Shard: "src-s2"},
				{Shard: "src-s1"},
			},
		},
	}
	// 2 -> 2 deterministic sorted mapping
	m := buildTargetShardMap(specs, []string{"dst-s2", "dst-s1"}, nil)
	if m["src-s1"] != "dst-s1" || m["src-s2"] != "dst-s2" {
		t.Fatalf("unexpected 2->2 mapping: %+v", m)
	}
	// Explicit override respected when valid
	m = buildTargetShardMap(specs, []string{"dst-s1", "dst-s2"}, map[string]string{"src-s1": "dst-s2"})
	if m["src-s1"] != "dst-s2" {
		t.Fatalf("explicit override ignored: %+v", m)
	}
	// 3 -> 2 wraps deterministically across both target shards; numeric suffix ordering keeps s2 before s10
	specs[0].Chunks = append(specs[0].Chunks, shardedChunkSpec{Shard: "src-s10"})
	m = buildTargetShardMap(specs, []string{"dst-s1", "dst-s2"}, nil)
	if m["src-s1"] != "dst-s1" || m["src-s2"] != "dst-s2" || m["src-s10"] != "dst-s1" {
		t.Fatalf("unexpected 3->2 numeric mapping: %+v", m)
	}
}

func TestFilterShardedCollSpecsByNamespaces(t *testing.T) {
	specs := []shardedCollSpec{
		{NS: "db1.a"},
		{NS: "db1.b"},
		{NS: "db2.c1"},
		{NS: "db2.c2"},
		{NS: "db3.x"},
	}
	got := filterShardedCollSpecsByNamespaces(specs, []string{"db1", "db2.c1"})
	if len(got) != 3 || got[0].NS != "db1.a" || got[1].NS != "db1.b" || got[2].NS != "db2.c1" {
		t.Fatalf("unexpected namespace filter result: %+v", got)
	}
	if all := filterShardedCollSpecsByNamespaces(specs, nil); len(all) != len(specs) {
		t.Fatalf("empty whitelist should keep all specs, got %d", len(all))
	}
}
