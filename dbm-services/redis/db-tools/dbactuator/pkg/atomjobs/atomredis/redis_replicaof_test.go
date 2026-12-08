package atomredis

import (
	"testing"

	"dbm-services/redis/db-tools/dbactuator/pkg/consts"
)

func TestShouldWriteSlaveofInConfigFile(t *testing.T) {
	tests := []struct {
		dbType string
		want   bool
	}{
		// TendisPlus stores replication metadata in catalog RocksDB and rejects 3-token slaveof in redis.conf.
		{consts.TendisTypeTendisplusInsance, false},
		{consts.TendisTypePredixyTendisplusInstance, false},
		{consts.TendisTypePredixyTendisplusCluster, false},
		// Cache and TendisSSD persist slaveof/replicaof in redis.conf.
		{consts.TendisTypeRedisInstance, true},
		{consts.TendisTypeTwemproxyRedisInstance, true},
		{consts.TendisTypeTwemproxyTendisSSDInstance, true},
	}
	for _, tc := range tests {
		if got := shouldWriteSlaveofInConfigFile(tc.dbType); got != tc.want {
			t.Errorf("shouldWriteSlaveofInConfigFile(%q) = %v, want %v", tc.dbType, got, tc.want)
		}
	}
}
