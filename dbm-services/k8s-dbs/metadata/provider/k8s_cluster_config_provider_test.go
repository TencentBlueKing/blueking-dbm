package provider

import (
	"context"
	"errors"
	"testing"

	"k8s-dbs/metadata/dbaccess"
	metamodel "k8s-dbs/metadata/model"

	"github.com/stretchr/testify/require"
)

type activeConfigDB struct {
	dbaccess.K8sClusterConfigDbAccess
	list func(context.Context) ([]*metamodel.K8sClusterConfigModel, error)
}

func (d activeConfigDB) ListActive(ctx context.Context) ([]*metamodel.K8sClusterConfigModel, error) {
	return d.list(ctx)
}

func TestListActiveConfigsCopiesAllConfigurations(t *testing.T) {
	var models []*metamodel.K8sClusterConfigModel
	for id := uint64(1); id <= 125; id++ {
		models = append(models, &metamodel.K8sClusterConfigModel{
			ID: id, ClusterName: "cluster", APIServerURL: "https://localhost", Active: true,
			Token: "token", CACert: "ca", ClientCert: "cert", ClientKey: "key", Username: "user", Password: "password",
		})
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	provider := &K8sClusterConfigProviderImpl{dbAccess: activeConfigDB{
		list: func(received context.Context) ([]*metamodel.K8sClusterConfigModel, error) {
			require.Same(t, ctx, received)
			return models, nil
		},
	}}
	configs, err := provider.ListActiveConfigs(ctx)
	require.NoError(t, err)
	require.Len(t, configs, 125)
	for index, config := range configs {
		require.Equal(t, models[index].ID, config.ID)
		require.Equal(t, models[index].ClusterName, config.ClusterName)
		require.Equal(t, models[index].APIServerURL, config.APIServerURL)
		require.True(t, config.Active)
		require.Equal(t, "token", config.Token)
		require.Equal(t, "ca", config.CACert)
		require.Equal(t, "cert", config.ClientCert)
		require.Equal(t, "key", config.ClientKey)
		require.Equal(t, "user", config.Username)
		require.Equal(t, "password", config.Password)
	}
}

func TestListActiveConfigsEmptyAndError(t *testing.T) {
	for _, failure := range []error{nil, errors.New("database unavailable"), context.Canceled} {
		provider := &K8sClusterConfigProviderImpl{dbAccess: activeConfigDB{
			list: func(context.Context) ([]*metamodel.K8sClusterConfigModel, error) {
				return nil, failure
			},
		}}
		configs, err := provider.ListActiveConfigs(context.Background())
		require.ErrorIs(t, err, failure)
		require.Empty(t, configs)
	}
}
