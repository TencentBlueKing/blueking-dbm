package dbaccess

import (
	"errors"
	"testing"

	"github.com/stretchr/testify/require"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
)

func newBatchQueryTestDB(t *testing.T) *gorm.DB {
	t.Helper()
	db, err := gorm.Open(mysql.New(mysql.Config{
		DSN: "test:test@tcp(localhost:3306)/test", SkipInitializeWithVersion: true,
	}), &gorm.Config{DryRun: true, DisableAutomaticPing: true})
	require.NoError(t, err)
	sqlDB, err := db.DB()
	require.NoError(t, err)
	t.Cleanup(func() { _ = sqlDB.Close() })
	return db
}

func TestFindByDbmClusterIDsFullQuery(t *testing.T) {
	db := newBatchQueryTestDB(t)
	var query string
	require.NoError(t, db.Callback().Query().After("gorm:query").Register("test:full-clusters", func(tx *gorm.DB) {
		query = tx.Statement.SQL.String()
	}))
	dao := &K8sCrdClusterDbAccessImpl{db: db}
	clusters, err := dao.FindByDbmClusterIDs(nil)
	require.NoError(t, err)
	require.Empty(t, clusters)
	require.Empty(t, query)
	_, err = dao.FindByDbmClusterIDs([]uint64{101, 102})
	require.NoError(t, err)
	require.Contains(t, query, "SELECT * FROM `tb_k8s_crd_cluster`")
	require.Contains(t, query, "WHERE dbm_cluster_id IN (?,?)")
	require.Contains(t, query, "ORDER BY id")
}

func TestFindVMStorageClustersQuery(t *testing.T) {
	for _, byCrdID := range []bool{false, true} {
		db := newBatchQueryTestDB(t)
		var query string
		var args []interface{}
		require.NoError(t, db.Callback().Query().After("gorm:query").Register("test:vm-clusters", func(tx *gorm.DB) {
			query = tx.Statement.SQL.String()
			args = tx.Statement.Vars
			require.Contains(t, tx.Statement.Preloads, "Services")
		}))
		dao := &K8sCrdClusterDbAccessImpl{db: db}
		var ids, crdIDs []uint64
		if byCrdID {
			crdIDs = []uint64{222}
		} else {
			ids = []uint64{333}
		}
		_, err := dao.FindVMStorageClusters(ids, crdIDs)
		require.NoError(t, err)
		require.Contains(t, query, "c.bk_biz_id")
		require.Contains(t, query, "cfg.cluster_name AS k8s_cluster_name, r.chart_values")
		require.Contains(t, query, "r.k8s_cluster_config_id = c.k8s_cluster_config_id")
		require.Contains(t, query, "r.namespace = c.namespace AND r.release_name = c.cluster_name")
		require.Contains(t, query, "a.addon_type = ? AND c.topo_name = ?")
		if byCrdID {
			require.Contains(t, query, "c.id IN (?)")
			require.Equal(t, uint64(222), args[len(args)-1])
		} else {
			require.Contains(t, query, "c.dbm_cluster_id IN (?)")
			require.Equal(t, uint64(333), args[len(args)-1])
		}
	}
}

func TestFindRefsByDbmClusterIDsQuery(t *testing.T) {
	db := newBatchQueryTestDB(t)
	calls := 0
	var query string
	var args []interface{}
	require.NoError(t, db.Callback().Query().After("gorm:query").Register("test:capture-batch-clusters", func(tx *gorm.DB) {
		calls++
		query = tx.Statement.SQL.String()
		args = tx.Statement.Vars
	}))
	dao := &K8sCrdClusterDbAccessImpl{db: db}
	clusters, err := dao.FindRefsByDbmClusterIDs(nil)
	require.NoError(t, err)
	require.NotNil(t, clusters)
	require.Empty(t, clusters)
	require.Zero(t, calls)

	_, err = dao.FindRefsByDbmClusterIDs([]uint64{101, 102})
	require.NoError(t, err)
	require.Equal(t, 1, calls)
	require.Contains(t, query, "SELECT id, dbm_cluster_id, cluster_name, namespace, k8s_cluster_config_id FROM")
	require.Contains(t, query, "FROM `tb_k8s_crd_cluster`")
	require.Contains(t, query, "WHERE dbm_cluster_id IN (?,?)")
	require.Contains(t, query, "ORDER BY id")
	require.NotContains(t, query, "LIMIT")
	require.Equal(t, []interface{}{uint64(101), uint64(102)}, args)

	failure := errors.New("query failed")
	require.NoError(t, db.Callback().Query().Before("gorm:query").Register("test:fail-batch-clusters", func(tx *gorm.DB) {
		tx.AddError(failure)
	}))
	clusters, err = dao.FindRefsByDbmClusterIDs([]uint64{101})
	require.ErrorIs(t, err, failure)
	require.Nil(t, clusters)
}
