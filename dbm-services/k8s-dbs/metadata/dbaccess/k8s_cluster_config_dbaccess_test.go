package dbaccess

import (
	"context"
	"errors"
	"testing"

	"github.com/stretchr/testify/require"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
)

func TestListActiveConfigsQuery(t *testing.T) {
	db, err := gorm.Open(mysql.New(mysql.Config{
		DSN: "test:test@tcp(localhost:3306)/test", SkipInitializeWithVersion: true,
	}), &gorm.Config{DryRun: true, DisableAutomaticPing: true})
	require.NoError(t, err)
	sqlDB, err := db.DB()
	require.NoError(t, err)
	t.Cleanup(func() { _ = sqlDB.Close() })
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var query string
	var args []interface{}
	require.NoError(t, db.Callback().Query().After("gorm:query").Register("test:capture-active-configs", func(tx *gorm.DB) {
		query = tx.Statement.SQL.String()
		args = append(args, tx.Statement.Vars...)
		require.Same(t, ctx, tx.Statement.Context)
	}))
	dao := &K8sClusterConfigDbAccessImpl{db: db}
	_, err = dao.ListActive(ctx)
	require.NoError(t, err)
	require.Contains(t, query, "WHERE active = ?")
	require.Contains(t, query, "ORDER BY id ASC")
	require.NotContains(t, query, "LIMIT")
	require.Equal(t, []interface{}{true}, args)

	failure := errors.New("query failed")
	require.NoError(t, db.Callback().Query().Before("gorm:query").Register("test:fail-active-configs", func(tx *gorm.DB) {
		tx.AddError(failure)
	}))
	configs, err := dao.ListActive(ctx)
	require.ErrorIs(t, err, failure)
	require.Nil(t, configs)
}

func TestFindConfigNamesByIDsQuery(t *testing.T) {
	db := newBatchQueryTestDB(t)
	calls := 0
	var query string
	var args []interface{}
	require.NoError(t, db.Callback().Query().After("gorm:query").Register("test:capture-config-names", func(tx *gorm.DB) {
		calls++
		query = tx.Statement.SQL.String()
		args = tx.Statement.Vars
	}))
	dao := &K8sClusterConfigDbAccessImpl{db: db}
	configs, err := dao.FindNamesByIDs(nil)
	require.NoError(t, err)
	require.NotNil(t, configs)
	require.Empty(t, configs)
	require.Zero(t, calls)

	_, err = dao.FindNamesByIDs([]uint64{7, 8})
	require.NoError(t, err)
	require.Equal(t, 1, calls)
	require.Contains(t, query, "SELECT id, cluster_name FROM")
	require.Contains(t, query, "WHERE id IN (?,?)")
	require.NotContains(t, query, "active")
	require.NotContains(t, query, "LIMIT")
	require.Equal(t, []interface{}{uint64(7), uint64(8)}, args)

	failure := errors.New("query failed")
	require.NoError(t, db.Callback().Query().Before("gorm:query").Register("test:fail-config-names", func(tx *gorm.DB) {
		tx.AddError(failure)
	}))
	configs, err = dao.FindNamesByIDs([]uint64{7})
	require.ErrorIs(t, err, failure)
	require.Nil(t, configs)
}
