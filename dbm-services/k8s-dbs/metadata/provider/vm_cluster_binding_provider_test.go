package provider

import (
	"errors"
	commentity "k8s-dbs/common/entity"
	"k8s-dbs/metadata/dbaccess"
	metaentity "k8s-dbs/metadata/entity"
	metamodel "k8s-dbs/metadata/model"
	"testing"

	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

type vmBindingStoreStub struct {
	dbaccess.VMClusterBindingDbAccess
	create         func(*metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error)
	deleteBySelect func(uint64) (uint64, error)
}

func (s *vmBindingStoreStub) DeleteBySelectClusterID(id uint64) (uint64, error) {
	return s.deleteBySelect(id)
}

func TestVMClusterBindingDeleteBySelectClusterID(t *testing.T) {
	store := &vmBindingStoreStub{}
	p := &VMClusterBindingProviderImpl{dbAccess: store}
	for _, id := range []uint64{0, 1 << 63} {
		_, err := p.DeleteBySelectClusterID(id)
		require.Error(t, err)
	}

	var storeErr error
	store.deleteBySelect = func(id uint64) (uint64, error) {
		require.Equal(t, uint64(42), id)
		return 0, storeErr
	}
	rows, err := p.DeleteBySelectClusterID(42)
	require.NoError(t, err)
	require.Zero(t, rows)
	storeErr = errors.New("delete failed")
	_, err = p.DeleteBySelectClusterID(42)
	require.ErrorIs(t, err, storeErr)
}

func (s *vmBindingStoreStub) Create(m *metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error) {
	return s.create(m)
}

type vmBindingClusterStub struct {
	dbaccess.K8sCrdClusterDbAccess
	find func(uint64) (*metamodel.K8sCrdClusterModel, error)
}

func (s *vmBindingClusterStub) FindByID(id uint64) (*metamodel.K8sCrdClusterModel, error) {
	return s.find(id)
}

type vmBindingAddonStub struct {
	dbaccess.K8sCrdStorageAddonDbAccess
	find func(uint64) (*metamodel.K8sCrdStorageAddonModel, error)
}

func (s *vmBindingAddonStub) FindByID(id uint64) (*metamodel.K8sCrdStorageAddonModel, error) {
	return s.find(id)
}

func vmBindingContext() *commentity.DbsContext {
	return &commentity.DbsContext{BkAdditional: &commentity.BKAdditional{BkUserName: "operator"}}
}

func TestVMClusterBindingCreate(t *testing.T) {
	store := &vmBindingStoreStub{create: func(m *metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error) {
		require.Equal(t, uint64(0), m.ID)
		require.Equal(t, uint64(1), m.SelectClusterID)
		require.Equal(t, uint64(2), m.StorageClusterID)
		require.Equal(t, "operator", m.CreatedBy)
		require.Equal(t, "operator", m.UpdatedBy)
		m.ID = 9
		return m, nil
	}}
	p := &VMClusterBindingProviderImpl{
		dbAccess: store,
		clusterDbAccess: &vmBindingClusterStub{find: func(id uint64) (*metamodel.K8sCrdClusterModel, error) {
			topo := "select"
			if id == 2 {
				topo = "cluster"
			}
			return &metamodel.K8sCrdClusterModel{ID: id, AddonID: 7, TopoName: topo}, nil
		}},
		addonDbAccess: &vmBindingAddonStub{find: func(uint64) (*metamodel.K8sCrdStorageAddonModel, error) {
			return &metamodel.K8sCrdStorageAddonModel{AddonType: "victoriametrics"}, nil
		}},
	}
	result, err := p.CreateBinding(vmBindingContext(), &metaentity.VMClusterBindingEntity{
		ID: 123, SelectClusterID: 1, StorageClusterID: 2, CreatedBy: "forged", UpdatedBy: "forged",
	})
	require.NoError(t, err)
	require.Equal(t, uint64(9), result.ID)
	require.Equal(t, "operator", result.CreatedBy)
	store.create = func(*metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error) {
		return nil, dbaccess.ErrVMClusterBindingExists
	}
	_, err = p.CreateBinding(vmBindingContext(), &metaentity.VMClusterBindingEntity{SelectClusterID: 1, StorageClusterID: 2})
	require.ErrorIs(t, err, dbaccess.ErrVMClusterBindingExists)
}

func TestVMClusterBindingCreateValidation(t *testing.T) {
	failure := errors.New("database unavailable")
	for _, tc := range []struct {
		name                                string
		missingID, wrongTopologyID, nonVMID uint64
		self                                bool
		addonErr, clusterErr                error
	}{
		{name: "missing_select", missingID: 1},
		{name: "missing_storage", missingID: 2},
		{name: "select_topology", wrongTopologyID: 1},
		{name: "storage_topology", wrongTopologyID: 2},
		{name: "non_vm", nonVMID: 1},
		{name: "storage_non_vm", nonVMID: 2},
		{name: "missing_addon", addonErr: gorm.ErrRecordNotFound},
		{name: "self", self: true},
		{name: "cluster_error", clusterErr: failure},
	} {
		t.Run(tc.name, func(t *testing.T) {
			input := &metaentity.VMClusterBindingEntity{SelectClusterID: 1, StorageClusterID: 2}
			if tc.self {
				input.StorageClusterID = input.SelectClusterID
			}
			createCalled := false
			p := &VMClusterBindingProviderImpl{
				dbAccess: &vmBindingStoreStub{create: func(*metamodel.VMClusterBindingModel) (*metamodel.VMClusterBindingModel, error) {
					createCalled = true
					return nil, nil
				}},
				clusterDbAccess: &vmBindingClusterStub{find: func(id uint64) (*metamodel.K8sCrdClusterModel, error) {
					if tc.clusterErr != nil || id == tc.missingID {
						return nil, tc.clusterErr
					}
					topo := "select"
					if id == 2 {
						topo = "cluster"
					}
					if id == tc.wrongTopologyID {
						topo = "invalid"
					}
					return &metamodel.K8sCrdClusterModel{ID: id, AddonID: id, TopoName: topo}, nil
				}},
				addonDbAccess: &vmBindingAddonStub{find: func(id uint64) (*metamodel.K8sCrdStorageAddonModel, error) {
					addonType := "victoriametrics"
					if id == tc.nonVMID {
						addonType = "mysql"
					}
					return &metamodel.K8sCrdStorageAddonModel{AddonType: addonType}, tc.addonErr
				}},
			}
			_, err := p.CreateBinding(vmBindingContext(), input)
			require.Error(t, err)
			require.False(t, createCalled)
			if tc.clusterErr != nil {
				require.ErrorIs(t, err, tc.clusterErr)
			}
		})
	}
}
