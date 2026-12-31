//go:build integration

package testsuite

import (
	"context"
	commentity "k8s-dbs/common/entity"
	"k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/helper/testhelper"
	"k8s-dbs/metadata/model"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
	"gorm.io/driver/mysql"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

func TestVMClusterBindingDbAccess(t *testing.T) {
	t.Setenv("USE_LOCAL_MYSQL", "false")
	t.Setenv("MYSQL_SOCKET", "")
	ctx := context.Background()
	container, err := testhelper.NewMySQLContainerWrapper(ctx)
	require.NoError(t, err)
	require.NotNil(t, container)
	require.NotNil(t, container.MySQLContainer, "VM binding tests must use an isolated container")
	t.Cleanup(func() { require.NoError(t, container.Terminate(ctx)) })
	db, err := gorm.Open(mysql.Open(container.ConnStr), &gorm.Config{Logger: logger.Default.LogMode(logger.Silent)})
	require.NoError(t, err)
	sqlDB, err := db.DB()
	require.NoError(t, err)
	t.Cleanup(func() { require.NoError(t, sqlDB.Close()) })

	_, source, _, ok := runtime.Caller(0)
	require.True(t, ok)
	migration, err := os.ReadFile(filepath.Join(filepath.Dir(source), "../../../scripts/sql/0023_20261214_dbs_mysql.sql"))
	require.NoError(t, err)
	for _, statement := range strings.Split(string(migration), ";") {
		if strings.TrimSpace(statement) != "" {
			require.NoError(t, db.Exec(statement).Error)
		}
	}
	access := dbaccess.GetVMClusterBindingDbAccess(db)
	t.Run("bindings", func(t *testing.T) { verifyVMBindingLifecycle(t, access) })
	t.Run("pagination", func(t *testing.T) { verifyVMBindingPagination(t, access) })
	t.Run("delete by select cluster", func(t *testing.T) { verifyVMSelectCleanup(t, access) })
}

func verifyVMSelectCleanup(t *testing.T, access dbaccess.VMClusterBindingDbAccess) {
	t.Helper()
	for _, pair := range [][2]uint64{{41, 51}, {41, 52}, {42, 51}, {42, 41}} {
		_, err := access.Create(newVMBindingModel(pair[0], pair[1]))
		require.NoError(t, err)
	}
	_, err := access.DeleteBySelectClusterID(0)
	require.Error(t, err)
	rows, err := access.DeleteBySelectClusterID(41)
	require.NoError(t, err)
	require.Equal(t, uint64(2), rows)
	rows, err = access.DeleteBySelectClusterID(41)
	require.NoError(t, err)
	require.Zero(t, rows)

	other := uint64(42)
	items, count, err := access.ListByPage(&metaentity.VMClusterBindingQueryParams{SelectClusterID: &other},
		&commentity.Pagination{Page: 1, Limit: 10})
	require.NoError(t, err)
	require.Equal(t, uint64(2), count)
	require.Len(t, items, 2)
	require.Equal(t, uint64(41), items[0].StorageClusterID)
	require.Equal(t, uint64(51), items[1].StorageClusterID)
}

func newVMBindingModel(a, b uint64) *model.VMClusterBindingModel {
	return &model.VMClusterBindingModel{SelectClusterID: a, StorageClusterID: b, CreatedBy: "tester", UpdatedBy: "tester"}
}

func verifyVMBindingLifecycle(t *testing.T, access dbaccess.VMClusterBindingDbAccess) {
	t.Helper()
	first, err := access.Create(newVMBindingModel(1, 3))
	require.NoError(t, err)
	require.NotZero(t, first.ID)
	require.False(t, time.Time(first.CreatedAt).IsZero())
	require.False(t, time.Time(first.UpdatedAt).IsZero())
	_, err = access.Create(newVMBindingModel(1, 4))
	require.NoError(t, err)
	_, err = access.Create(newVMBindingModel(2, 3))
	require.NoError(t, err)
	_, err = access.Create(newVMBindingModel(1, 3))
	require.ErrorIs(t, err, dbaccess.ErrVMClusterBindingExists)
	rows, err := access.DeleteByClusterIDs(1, 3)
	require.NoError(t, err)
	require.Equal(t, uint64(1), rows)
	rows, err = access.DeleteByClusterIDs(1, 3)
	require.NoError(t, err)
	require.Zero(t, rows)
	a, x := uint64(1), uint64(3)
	page := &commentity.Pagination{Page: 1, Limit: 10}
	items, count, err := access.ListByPage(&metaentity.VMClusterBindingQueryParams{SelectClusterID: &a}, page)
	require.NoError(t, err)
	require.Equal(t, uint64(1), count)
	require.Len(t, items, 1)
	require.Equal(t, uint64(4), items[0].StorageClusterID)
	items, count, err = access.ListByPage(&metaentity.VMClusterBindingQueryParams{StorageClusterID: &x}, page)
	require.NoError(t, err)
	require.Equal(t, uint64(1), count)
	require.Len(t, items, 1)
	require.Equal(t, uint64(2), items[0].SelectClusterID)
	input := newVMBindingModel(1, 3)
	input.CreatedBy, input.UpdatedBy = "rebinder", "rebinder"
	rebound, err := access.Create(input)
	require.NoError(t, err)
	require.Greater(t, rebound.ID, first.ID)
	require.Equal(t, "rebinder", rebound.CreatedBy)
	require.False(t, time.Time(rebound.CreatedAt).Before(time.Time(first.CreatedAt)))
}

func verifyVMBindingPagination(t *testing.T, access dbaccess.VMClusterBindingDbAccess) {
	t.Helper()
	for _, pair := range [][2]uint64{{10, 32}, {10, 30}, {10, 31}, {12, 30}, {11, 30}} {
		_, err := access.Create(newVMBindingModel(pair[0], pair[1]))
		require.NoError(t, err)
	}
	a, b := uint64(10), uint64(30)
	forward := &metaentity.VMClusterBindingQueryParams{SelectClusterID: &a}
	reverse := &metaentity.VMClusterBindingQueryParams{StorageClusterID: &b}
	items, count, err := access.ListByPage(forward, &commentity.Pagination{Page: 2, Limit: 1})
	require.NoError(t, err)
	require.Equal(t, uint64(3), count)
	require.Len(t, items, 1)
	require.Equal(t, uint64(31), items[0].StorageClusterID)
	items, count, err = access.ListByPage(reverse, &commentity.Pagination{Page: 2, Limit: 1})
	require.NoError(t, err)
	require.Equal(t, uint64(3), count)
	require.Len(t, items, 1)
	require.Equal(t, uint64(11), items[0].SelectClusterID)
	items, count, err = access.ListByPage(&metaentity.VMClusterBindingQueryParams{
		SelectClusterID: &a, StorageClusterID: &b,
	}, &commentity.Pagination{Page: 1, Limit: 10})
	require.NoError(t, err)
	require.Equal(t, uint64(1), count)
	require.Len(t, items, 1)
	items, count, err = access.ListByPage(forward, &commentity.Pagination{Page: 4, Limit: 1})
	require.NoError(t, err)
	require.Equal(t, uint64(3), count)
	require.NotNil(t, items)
	require.Empty(t, items)
	a = 999
	items, count, err = access.ListByPage(forward, &commentity.Pagination{Page: 1, Limit: 10})
	require.NoError(t, err)
	require.Zero(t, count)
	require.NotNil(t, items)
	require.Empty(t, items)
}
