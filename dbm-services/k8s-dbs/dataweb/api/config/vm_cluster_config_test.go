package config

import (
	"testing"

	coreconst "k8s-dbs/core/constant"
	webreq "k8s-dbs/dataweb/vo/request"

	"github.com/stretchr/testify/require"
	"k8s.io/apimachinery/pkg/api/resource"
)

func TestBuildComponentsInSelectReadsStorageNodeFromExtraArgs(t *testing.T) {
	components, err := (&VMClusterConfigBuilder{}).buildComponentsInSelect(
		&webreq.ClusterInstallRequest{
			ResourceConfig: webreq.ResourceConfig{
				ComponentList: []webreq.Component{{
					ComponentName: coreconst.VMSelect,
					Replicas:      2,
					RequestCPU:    resource.MustParse("1"),
					RequestMemory: resource.MustParse("2Gi"),
					Env: map[string]interface{}{
						"EXTRA_ARGS": map[string]interface{}{
							"storageNode": "test-2-vmstorage-0.test-2-vmstorage-headless.vm-zbin-10.svc.cluster.local:8401",
						},
					},
				}},
			},
		},
		"1.115.0",
	)
	require.NoError(t, err)
	require.Len(t, components, 1)

	extraArgs, ok := components[0].Env["EXTRA_ARGS"].(map[string]interface{})
	require.True(t, ok)
	require.Equal(
		t,
		"test-2-vmstorage-0.test-2-vmstorage-headless.vm-zbin-10.svc.cluster.local:8401",
		extraArgs["storageNode"],
	)
}

func TestBuildComponentsInSelectPrefersTopLevelStorageNode(t *testing.T) {
	components, err := (&VMClusterConfigBuilder{}).buildComponentsInSelect(
		&webreq.ClusterInstallRequest{
			ResourceConfig: webreq.ResourceConfig{
				ComponentList: []webreq.Component{{
					ComponentName: coreconst.VMSelect,
					StorageNode:   "legacy.example.com:8401",
					Env: map[string]interface{}{
						"EXTRA_ARGS": map[string]interface{}{
							"storageNode": "test-2.example.com:8401",
						},
					},
				}},
			},
		},
		"1.115.0",
	)
	require.NoError(t, err)
	require.Len(t, components, 1)

	extraArgs, ok := components[0].Env["EXTRA_ARGS"].(map[string]interface{})
	require.True(t, ok)
	require.Equal(t, "legacy.example.com:8401", extraArgs["storageNode"])
}
