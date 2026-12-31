package cleanup

import (
	"errors"
	commentity "k8s-dbs/common/entity"
	coreconst "k8s-dbs/core/constant"
	metaentity "k8s-dbs/metadata/entity"
	"testing"

	"github.com/stretchr/testify/require"
)

func TestRegistryClean(t *testing.T) {
	ctx := &commentity.DbsContext{}
	cluster := &metaentity.K8sCrdClusterEntity{
		ID: 42, DbmClusterID: 99, TopoName: coreconst.VMQueryTopo,
		AddonInfo: &metaentity.K8sCrdStorageAddonEntity{AddonType: string(coreconst.Victoriametrics)},
	}
	var deleted []uint64
	var otherCalls int
	registry := Registry{
		coreconst.Victoriametrics: NewVMCleaner(func(id uint64) (uint64, error) {
			deleted = append(deleted, id)
			return 0, nil
		}),
		coreconst.Surreal: func(gotCtx *commentity.DbsContext, gotCluster *metaentity.K8sCrdClusterEntity) error {
			require.Same(t, ctx, gotCtx)
			require.Same(t, cluster, gotCluster)
			otherCalls++
			return nil
		},
	}
	require.NoError(t, registry.Clean(ctx, cluster))
	require.Equal(t, []uint64{42}, deleted)
	cluster.TopoName = coreconst.VMClusterTopo
	require.NoError(t, registry.Clean(ctx, cluster))
	cluster.AddonInfo.AddonType = string(coreconst.Milvus)
	cluster.TopoName = coreconst.VMQueryTopo
	require.NoError(t, registry.Clean(ctx, cluster))
	require.Zero(t, otherCalls)
	cluster.AddonInfo.AddonType = string(coreconst.Surreal)
	require.NoError(t, registry.Clean(ctx, cluster))
	require.Equal(t, 1, otherCalls)
	require.Equal(t, []uint64{42}, deleted)
}

func TestRegistryCleanError(t *testing.T) {
	cause := errors.New("delete failed")
	registry := Registry{
		coreconst.Victoriametrics: NewVMCleaner(func(uint64) (uint64, error) { return 0, cause }),
	}
	err := registry.Clean(&commentity.DbsContext{}, &metaentity.K8sCrdClusterEntity{
		ID: 42, TopoName: coreconst.VMQueryTopo,
		AddonInfo: &metaentity.K8sCrdStorageAddonEntity{AddonType: string(coreconst.Victoriametrics)},
	})
	require.ErrorIs(t, err, cause)
	require.ErrorContains(t, err, "victoriametrics")
	require.ErrorContains(t, err, "42")
}
