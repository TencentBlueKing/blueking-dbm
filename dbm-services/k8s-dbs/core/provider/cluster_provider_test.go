package provider

import (
	"errors"
	commentity "k8s-dbs/common/entity"
	"k8s-dbs/core/cleanup"
	coreconst "k8s-dbs/core/constant"
	dbserrors "k8s-dbs/errors"
	metaentity "k8s-dbs/metadata/entity"
	metaprovider "k8s-dbs/metadata/provider"
	"testing"

	"github.com/stretchr/testify/require"
)

type cleanupClusterStub struct {
	metaprovider.K8sCrdClusterProvider
	record func(string)
}

func (s cleanupClusterStub) DeleteClusterByID(uint64) (uint64, error) {
	s.record("cluster")
	return 1, nil
}

type cleanupComponentStub struct {
	metaprovider.K8sCrdComponentProvider
	record func(string)
}

func (s cleanupComponentStub) DeleteComponentByClusterID(uint64) (uint64, error) {
	s.record("component")
	return 1, nil
}

type cleanupTagStub struct {
	metaprovider.K8sCrdClusterTagProvider
	record func(string)
}

func (s cleanupTagStub) DeleteByClusterID(*commentity.DbsContext, uint64) (uint64, error) {
	s.record("tag")
	return 1, nil
}

type cleanupReleaseStub struct {
	metaprovider.AddonClusterReleaseProvider
	record func(string)
}

func (s cleanupReleaseStub) FindByParams(*metaentity.ClusterReleaseQueryParams) (*metaentity.AddonClusterReleaseEntity, error) {
	return &metaentity.AddonClusterReleaseEntity{ID: 1}, nil
}

func (s cleanupReleaseStub) DeleteClusterReleaseByID(uint64) (uint64, error) {
	s.record("release")
	return 1, nil
}

func TestClearClusterRelateMeta(t *testing.T) {
	var calls []string
	record := func(step string) { calls = append(calls, step) }
	p := &ClusterProvider{
		clusterMetaProvider:   cleanupClusterStub{record: record},
		componentMetaProvider: cleanupComponentStub{record: record},
		ClusterTagProvider:    cleanupTagStub{record: record},
		releaseMetaProvider:   cleanupReleaseStub{record: record},
	}
	builder := ClusterProviderBuilder{}
	unbindErr := errors.New("unbind failed")
	builder.WithAddonMetaCleaners(cleanup.Registry{
		coreconst.Victoriametrics: cleanup.NewVMCleaner(func(id uint64) (uint64, error) {
			require.Equal(t, uint64(42), id)
			record("unbind")
			return 0, unbindErr
		}),
	})(p)
	ctx := &commentity.DbsContext{}
	cluster := &metaentity.K8sCrdClusterEntity{
		ID: 42, TopoName: coreconst.VMQueryTopo,
		AddonInfo: &metaentity.K8sCrdStorageAddonEntity{AddonType: string(coreconst.Victoriametrics)},
	}
	err := p.clearClusterRelateMeta(ctx, cluster)
	var dbsErr *dbserrors.K8sDbsError
	require.ErrorAs(t, err, &dbsErr)
	require.Equal(t, dbserrors.DeleteClusterError, dbsErr.Code)
	require.ErrorContains(t, err, unbindErr.Error())
	require.Equal(t, []string{"unbind"}, calls)

	calls = nil
	unbindErr = nil
	require.NoError(t, p.clearClusterRelateMeta(ctx, cluster))
	require.Equal(t, []string{"unbind", "cluster", "component", "tag", "release"}, calls)

	calls = nil
	cluster.AddonInfo.AddonType = string(coreconst.Milvus)
	require.NoError(t, p.clearClusterRelateMeta(ctx, cluster))
	require.Equal(t, []string{"cluster", "component", "tag", "release"}, calls)
}
