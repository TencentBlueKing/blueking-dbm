package provider

import (
	"errors"
	"k8s-dbs/metadata/dbaccess"
	"k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/model"
	"testing"

	"github.com/stretchr/testify/require"
)

type vmStorageDBStub struct {
	dbaccess.K8sCrdClusterDbAccess
	find func([]uint64, []uint64) ([]model.VMStorageCluster, error)
}

func (s *vmStorageDBStub) FindVMStorageClusters(ids, crdIDs []uint64) ([]model.VMStorageCluster, error) {
	return s.find(ids, crdIDs)
}

func vmStorageTestServices() []model.K8sClusterServiceModel {
	const annotations = `{"service.kubernetes.io/tke-existed-lbid":"lb-test"}`
	return []model.K8sClusterServiceModel{
		{ServiceName: "vm-vminsert-vminsert-clb", ExternalAddrs: "vm.example.com:8480", Annotations: annotations},
		{ServiceName: "vm-vmselect-vmselect-clb", ExternalAddrs: "vm.example.com:8481", Annotations: annotations},
		{ServiceName: "vm-vmstorage-clb-storage-1", ExternalAddrs: "vm.example.com:8001", Annotations: annotations},
		{ServiceName: "vm-vmstorage-clb-storage-0", ExternalAddrs: "vm.example.com:8000", Annotations: annotations},
	}
}

func TestVMStorageSummaries(t *testing.T) {
	for _, byCrdID := range []bool{false, true} {
		var ids, crdIDs []uint64
		if byCrdID {
			crdIDs = []uint64{222}
		} else {
			ids = []uint64{333}
		}
		calls := 0
		p := &K8sCrdClusterProviderImpl{clusterDbAccess: &vmStorageDBStub{
			find: func(gotIDs, gotCrdIDs []uint64) ([]model.VMStorageCluster, error) {
				calls++
				require.Equal(t, ids, gotIDs)
				require.Equal(t, crdIDs, gotCrdIDs)
				return []model.VMStorageCluster{{
					ID: 222, DbmClusterID: 333, BkBizID: 1, ClusterName: "vm", Namespace: "ns", K8sClusterName: "k8s-a",
					ChartValues: `{"componentList":[{"componentName":"vmstorage","replicas":2}]}`,
					Services:    vmStorageTestServices(),
				}}, nil
			},
		}}
		summaries, err := p.FindVMStorageSummaries(ids, crdIDs)
		require.NoError(t, err)
		require.Equal(t, 1, calls)
		require.Equal(t, []entity.VMStorageSummary{{
			ID: 222, DbmClusterID: 333, BkBizID: 1, ClusterName: "vm", Namespace: "ns", K8sClusterName: "k8s-a",
			VMStorageReplicas: 2, StorageEntryEnabled: true,
			StorageEntryNodes: []string{"vm.example.com:8000", "vm.example.com:8001"},
		}}, summaries)
	}
}

func TestVMStorageSummariesEmptyAndError(t *testing.T) {
	failure := errors.New("database unavailable")
	for _, wantErr := range []error{nil, failure} {
		p := &K8sCrdClusterProviderImpl{clusterDbAccess: &vmStorageDBStub{
			find: func([]uint64, []uint64) ([]model.VMStorageCluster, error) { return nil, wantErr },
		}}
		summaries, err := p.FindVMStorageSummaries([]uint64{333}, nil)
		if wantErr != nil {
			require.ErrorIs(t, err, wantErr)
			require.Nil(t, summaries)
		} else {
			require.NoError(t, err)
			require.NotNil(t, summaries)
			require.Empty(t, summaries)
		}
	}
}

func TestVMStorageReplicas(t *testing.T) {
	require.Equal(t, 2, vmStorageReplicas(`{"componentList":[
        {"componentName":"vmselect","replicas":4},{"componentName":"vmstorage","replicas":2}]}`))
	for _, invalid := range []string{
		"", "{}", `{"componentList":[{"componentName":"vmstorage","replicas":-1}]}`,
		`{"componentList":[{"componentName":"vmstorage","replicas":1},{"componentName":"vmstorage","replicas":2}]}`,
	} {
		require.Zero(t, vmStorageReplicas(invalid))
	}
}

func TestVMStorageEntryNodes(t *testing.T) {
	services := vmStorageTestServices()
	cluster := model.VMStorageCluster{ClusterName: "vm", Services: services}
	nodes, enabled := vmStorageEntryNodes(cluster, 2)
	require.True(t, enabled)
	require.Equal(t, []string{"vm.example.com:8000", "vm.example.com:8001"}, nodes)
	for _, replicas := range []int{0, 3, 481} {
		nodes, enabled := vmStorageEntryNodes(cluster, replicas)
		require.False(t, enabled)
		require.Nil(t, nodes)
	}
	cluster.Services = services[:2]
	nodes, enabled = vmStorageEntryNodes(cluster, 2)
	require.False(t, enabled, "源 CLB 不能替代实例 Service")
	require.Nil(t, nodes)
	for _, tt := range []struct {
		name   string
		change func(s *model.K8sClusterServiceModel)
	}{
		{"pending VIP", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "" }},
		{"wrong VIP", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "other.example.com:8000" }},
		{"wrong port", func(s *model.K8sClusterServiceModel) { s.ExternalAddrs = "vm.example.com:8001" }},
		{"wrong instance", func(s *model.K8sClusterServiceModel) { s.ServiceName = "vm-vmstorage-clb-storage-2" }},
		{"invalid annotations", func(s *model.K8sClusterServiceModel) { s.Annotations = "invalid" }},
		{"wrong CLB", func(s *model.K8sClusterServiceModel) {
			s.Annotations = `{"service.kubernetes.io/loadbalance-id":"other"}`
		}},
		{"conflicting CLBs", func(s *model.K8sClusterServiceModel) {
			s.Annotations = `{"service.kubernetes.io/tke-existed-lbid":"lb-test","service.kubernetes.io/loadbalance-id":"other"}`
		}},
	} {
		t.Run(tt.name, func(t *testing.T) {
			cluster.Services = append([]model.K8sClusterServiceModel(nil), services...)
			tt.change(&cluster.Services[3])
			nodes, enabled := vmStorageEntryNodes(cluster, 2)
			require.False(t, enabled)
			require.Nil(t, nodes)
		})
	}
}
