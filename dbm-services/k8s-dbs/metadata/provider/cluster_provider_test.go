package provider

import (
	"errors"
	"fmt"
	"k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	models "k8s-dbs/metadata/model"
	"testing"

	"github.com/stretchr/testify/require"
)

type batchClusterDBStub struct {
	dbaccess.K8sCrdClusterDbAccess
	find func([]uint64) ([]*models.K8sCrdClusterModel, error)
}

func (s *batchClusterDBStub) FindRefsByDbmClusterIDs(ids []uint64) ([]*models.K8sCrdClusterModel, error) {
	return s.find(ids)
}

type batchConfigDBStub struct {
	dbaccess.K8sClusterConfigDbAccess
	find func([]uint64) ([]*models.K8sClusterConfigModel, error)
}

func (s *batchConfigDBStub) FindNamesByIDs(ids []uint64) ([]*models.K8sClusterConfigModel, error) {
	return s.find(ids)
}

type fullClusterDBStub struct {
	dbaccess.K8sCrdClusterDbAccess
	find func([]uint64) ([]*models.K8sCrdClusterModel, error)
}

func (s *fullClusterDBStub) FindByDbmClusterIDs(ids []uint64) ([]*models.K8sCrdClusterModel, error) {
	return s.find(ids)
}

type fullClusterAddonStub struct {
	dbaccess.K8sCrdStorageAddonDbAccess
}

func (s *fullClusterAddonStub) FindByID(uint64) (*models.K8sCrdStorageAddonModel, error) {
	return &models.K8sCrdStorageAddonModel{ID: 3, AddonType: "victoriametrics", Topologies: "[]"}, nil
}

type fullClusterTagsStub struct {
	dbaccess.K8sCrdClusterTagDbAccess
}

func (s *fullClusterTagsStub) FindByClusterID(uint64) ([]*models.K8sCrdClusterTagModel, error) {
	return []*models.K8sCrdClusterTagModel{{ClusterTag: "production"}}, nil
}

type fullClusterConfigStub struct {
	dbaccess.K8sClusterConfigDbAccess
	calls int
}

func (s *fullClusterConfigStub) FindByID(id uint64) (*models.K8sClusterConfigModel, error) {
	s.calls++
	if s.calls%2 == 0 {
		return nil, errors.New("live cluster lookup unavailable")
	}
	return &models.K8sClusterConfigModel{ID: id, ClusterName: "k8s-a"}, nil
}

func TestFindByDbmClusterIDsFullDetails(t *testing.T) {
	config := &fullClusterConfigStub{}
	p := &K8sCrdClusterProviderImpl{
		clusterDbAccess: &fullClusterDBStub{find: func(ids []uint64) ([]*models.K8sCrdClusterModel, error) {
			require.Equal(t, []uint64{999, 102, 101, 102}, ids)
			return []*models.K8sCrdClusterModel{
				{ID: 1, DbmClusterID: 101, AddonID: 3, K8sClusterConfigID: 7, ClusterName: "first", Status: "Running"},
				{ID: 2, DbmClusterID: 102, AddonID: 3, K8sClusterConfigID: 7, ClusterName: "second", Status: "Running"},
				{ID: 3, DbmClusterID: 101, ClusterName: "duplicate"},
			}, nil
		}},
		addonDbAccess: &fullClusterAddonStub{}, clusterTagDbAccess: &fullClusterTagsStub{},
		k8sClusterConfigDbAccess: config,
	}
	clusters, err := p.FindByDbmClusterIDs([]uint64{999, 102, 101, 102})
	require.NoError(t, err)
	require.Len(t, clusters, 3)
	for idx, wantID := range []uint64{102, 101, 102} {
		require.Equal(t, wantID, clusters[idx].DbmClusterID)
		require.Equal(t, "victoriametrics", clusters[idx].AddonInfo.AddonType)
		require.Equal(t, "production", clusters[idx].Tags[0].ClusterTag)
		require.Equal(t, "k8s-a", clusters[idx].K8sClusterConfig.ClusterName)
		require.Equal(t, "Running", clusters[idx].Status)
	}
	require.Equal(t, "first", clusters[1].ClusterName)
	require.Same(t, clusters[0], clusters[2])
	require.Equal(t, 4, config.calls)
}

func TestFindRefsByDbmClusterIDsSummary(t *testing.T) {
	clusterCalls, configCalls := 0, 0
	p := &K8sCrdClusterProviderImpl{
		clusterDbAccess: &batchClusterDBStub{find: func(ids []uint64) ([]*models.K8sCrdClusterModel, error) {
			clusterCalls++
			require.Equal(t, []uint64{999, 102, 101, 103}, ids)
			return []*models.K8sCrdClusterModel{
				{ID: 1, DbmClusterID: 101, ClusterName: "first", Namespace: "ns-a", K8sClusterConfigID: 7},
				{ID: 2, DbmClusterID: 102, ClusterName: "second", Namespace: "ns-b", K8sClusterConfigID: 7},
				{ID: 3, DbmClusterID: 101, ClusterName: "duplicate", Namespace: "ns-c", K8sClusterConfigID: 9},
				{ID: 4, DbmClusterID: 103, ClusterName: "third", Namespace: "ns-d", K8sClusterConfigID: 8},
			}, nil
		}},
		k8sClusterConfigDbAccess: &batchConfigDBStub{find: func(ids []uint64) ([]*models.K8sClusterConfigModel, error) {
			configCalls++
			require.Equal(t, []uint64{7, 8}, ids)
			return []*models.K8sClusterConfigModel{
				{ID: 8, ClusterName: "k8s-b"},
				{ID: 7, ClusterName: "k8s-a"},
			}, nil
		}},
	}
	clusters, err := p.FindRefsByDbmClusterIDs([]uint64{999, 102, 101, 102, 103})
	require.NoError(t, err)
	first := &metaentity.K8sCrdClusterEntity{
		ID: 1, DbmClusterID: 101, ClusterName: "first", Namespace: "ns-a", K8sClusterConfigID: 7,
		K8sClusterConfig: &metaentity.K8sClusterConfigEntity{ID: 7, ClusterName: "k8s-a"},
	}
	second := &metaentity.K8sCrdClusterEntity{
		ID: 2, DbmClusterID: 102, ClusterName: "second", Namespace: "ns-b", K8sClusterConfigID: 7,
		K8sClusterConfig: &metaentity.K8sClusterConfigEntity{ID: 7, ClusterName: "k8s-a"},
	}
	third := &metaentity.K8sCrdClusterEntity{
		ID: 4, DbmClusterID: 103, ClusterName: "third", Namespace: "ns-d", K8sClusterConfigID: 8,
		K8sClusterConfig: &metaentity.K8sClusterConfigEntity{ID: 8, ClusterName: "k8s-b"},
	}
	require.Equal(t, []*metaentity.K8sCrdClusterEntity{second, first, second, third}, clusters)
	require.Equal(t, 1, clusterCalls)
	require.Equal(t, 1, configCalls)
}

func TestFindRefsByDbmClusterIDsQueryCount(t *testing.T) {
	for _, count := range []int{1, 10, 50, 100} {
		t.Run(fmt.Sprint(count), func(t *testing.T) {
			ids := make([]uint64, count)
			clusterModels := make([]*models.K8sCrdClusterModel, count)
			for idx := range ids {
				ids[idx] = uint64(idx + 1)
				clusterModels[idx] = &models.K8sCrdClusterModel{
					ID: ids[idx], DbmClusterID: ids[idx], K8sClusterConfigID: 7,
				}
			}
			clusterCalls, configCalls := 0, 0
			p := &K8sCrdClusterProviderImpl{
				clusterDbAccess: &batchClusterDBStub{find: func(got []uint64) ([]*models.K8sCrdClusterModel, error) {
					clusterCalls++
					require.Equal(t, ids, got)
					return clusterModels, nil
				}},
				k8sClusterConfigDbAccess: &batchConfigDBStub{find: func(got []uint64) ([]*models.K8sClusterConfigModel, error) {
					configCalls++
					require.Equal(t, []uint64{7}, got)
					return []*models.K8sClusterConfigModel{{ID: 7, ClusterName: "k8s"}}, nil
				}},
			}
			clusters, err := p.FindRefsByDbmClusterIDs(ids)
			require.NoError(t, err)
			require.Len(t, clusters, count)
			require.Equal(t, 1, clusterCalls)
			require.Equal(t, 1, configCalls)
		})
	}
}

func TestFindRefsByDbmClusterIDsEmpty(t *testing.T) {
	p := &K8sCrdClusterProviderImpl{}
	clusters, err := p.FindRefsByDbmClusterIDs(nil)
	require.NoError(t, err)
	require.NotNil(t, clusters)
	require.Empty(t, clusters)

	calls := 0
	p.clusterDbAccess = &batchClusterDBStub{find: func(ids []uint64) ([]*models.K8sCrdClusterModel, error) {
		calls++
		require.Equal(t, []uint64{999}, ids)
		return nil, nil
	}}
	clusters, err = p.FindRefsByDbmClusterIDs([]uint64{999})
	require.NoError(t, err)
	require.NotNil(t, clusters)
	require.Empty(t, clusters)
	require.Equal(t, 1, calls)
}

func TestFindRefsByDbmClusterIDsErrors(t *testing.T) {
	failure := errors.New("database unavailable")
	t.Run("cluster_query", func(t *testing.T) {
		p := &K8sCrdClusterProviderImpl{
			clusterDbAccess: &batchClusterDBStub{find: func([]uint64) ([]*models.K8sCrdClusterModel, error) {
				return nil, failure
			}},
		}
		clusters, err := p.FindRefsByDbmClusterIDs([]uint64{101})
		require.ErrorIs(t, err, failure)
		require.Nil(t, clusters)
	})
	for _, missing := range []bool{false, true} {
		t.Run(fmt.Sprintf("config_missing_%t", missing), func(t *testing.T) {
			p := &K8sCrdClusterProviderImpl{
				clusterDbAccess: &batchClusterDBStub{find: func([]uint64) ([]*models.K8sCrdClusterModel, error) {
					return []*models.K8sCrdClusterModel{{ID: 1, DbmClusterID: 101, K8sClusterConfigID: 7}}, nil
				}},
				k8sClusterConfigDbAccess: &batchConfigDBStub{find: func([]uint64) ([]*models.K8sClusterConfigModel, error) {
					if missing {
						return nil, nil
					}
					return nil, failure
				}},
			}
			clusters, err := p.FindRefsByDbmClusterIDs([]uint64{101})
			if missing {
				require.EqualError(t, err, "k8s cluster config 7 not found for cluster_id 101")
			} else {
				require.ErrorIs(t, err, failure)
			}
			require.Nil(t, clusters)
		})
	}
}
