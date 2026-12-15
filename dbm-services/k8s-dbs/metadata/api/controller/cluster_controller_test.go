package controller

import (
	"encoding/json"
	dbserrors "k8s-dbs/errors"
	"k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/provider"
	"k8s-dbs/metadata/vo/request"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

type batchClusterProviderStub struct {
	provider.K8sCrdClusterProvider
	find   func([]uint64) ([]*entity.K8sCrdClusterEntity, error)
	findVM func([]uint64, []uint64) ([]entity.VMStorageSummary, error)
}

func (p *batchClusterProviderStub) FindRefsByDbmClusterIDs(ids []uint64) ([]*entity.K8sCrdClusterEntity, error) {
	return p.find(ids)
}

func (p *batchClusterProviderStub) FindVMStorageSummaries(
	clusterIDs, crdClusterIDs []uint64,
) ([]entity.VMStorageSummary, error) {
	return p.findVM(clusterIDs, crdClusterIDs)
}

func TestBatchGetClusterRefsByClusterIDsResponse(t *testing.T) {
	stub := &batchClusterProviderStub{find: func(ids []uint64) ([]*entity.K8sCrdClusterEntity, error) {
		require.Equal(t, []uint64{999, 101, 101}, ids)
		cluster := &entity.K8sCrdClusterEntity{
			ID: 1, DbmClusterID: 101, ClusterName: "redis-a", Namespace: "ns-a",
			K8sClusterConfig: &entity.K8sClusterConfigEntity{ID: 7, ClusterName: "k8s-a"},
		}
		return []*entity.K8sCrdClusterEntity{cluster, cluster}, nil
	}}
	w := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(w)
	ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/refs/batch",
		strings.NewReader(`{"clusterIds":[999,101,101]}`))
	ctx.Request.Header.Set("Content-Type", "application/json")
	NewClusterController(stub).BatchGetClusterRefsByClusterIDs(ctx)

	require.Equal(t, http.StatusOK, w.Code)
	require.JSONEq(t, `{
		"result":true,"code":200,"message":"success","error":null,
		"data":[
			{"dbmClusterId":101,"clusterName":"redis-a","namespace":"ns-a","k8sClusterName":"k8s-a"},
			{"dbmClusterId":101,"clusterName":"redis-a","namespace":"ns-a","k8sClusterName":"k8s-a"}
		]
	}`, w.Body.String())
}

func TestBatchGetClusterRefsByClusterIDsNotFound(t *testing.T) {
	stub := &batchClusterProviderStub{find: func(ids []uint64) ([]*entity.K8sCrdClusterEntity, error) {
		require.Equal(t, []uint64{999}, ids)
		return []*entity.K8sCrdClusterEntity{}, nil
	}}
	w := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(w)
	ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/refs/batch",
		strings.NewReader(`{"clusterIds":[999]}`))
	ctx.Request.Header.Set("Content-Type", "application/json")
	NewClusterController(stub).BatchGetClusterRefsByClusterIDs(ctx)

	require.Equal(t, http.StatusOK, w.Code)
	require.JSONEq(t, `{"result":true,"code":200,"data":[],"message":"success","error":null}`, w.Body.String())
}

func TestBatchGetClusterRefsByClusterIDs(t *testing.T) {
	tests := []struct {
		name     string
		count    int
		wantCode dbserrors.ErrorCode
	}{
		{name: "maximum", count: request.MaxBatchClusterIDs, wantCode: http.StatusOK},
		{name: "over_limit", count: request.MaxBatchClusterIDs + 1, wantCode: dbserrors.ParameterInvalidError},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			ids := make([]uint64, tt.count)
			for idx := range ids {
				ids[idx] = uint64(idx + 1)
			}
			body, err := json.Marshal(request.BatchGetClusterRefsRequest{ClusterIDs: ids})
			require.NoError(t, err)
			called := false
			stub := &batchClusterProviderStub{find: func(clusterIDs []uint64) ([]*entity.K8sCrdClusterEntity, error) {
				called = true
				require.Equal(t, ids, clusterIDs)
				return []*entity.K8sCrdClusterEntity{}, nil
			}}
			w := httptest.NewRecorder()
			ctx, _ := gin.CreateTestContext(w)
			ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/refs/batch", strings.NewReader(string(body)))
			ctx.Request.Header.Set("Content-Type", "application/json")
			NewClusterController(stub).BatchGetClusterRefsByClusterIDs(ctx)

			require.Equal(t, http.StatusOK, w.Code)
			require.Equal(t, tt.wantCode == http.StatusOK, called)
			var result struct {
				Result bool                `json:"result"`
				Code   dbserrors.ErrorCode `json:"code"`
			}
			require.NoError(t, json.Unmarshal(w.Body.Bytes(), &result))
			require.Equal(t, tt.wantCode, result.Code)
			require.Equal(t, tt.wantCode == http.StatusOK, result.Result)
		})
	}
}

func TestBatchGetVMStorageSummariesByClusterIDs(t *testing.T) {
	stub := &batchClusterProviderStub{findVM: func(clusterIDs, crdClusterIDs []uint64) ([]entity.VMStorageSummary, error) {
		require.Equal(t, []uint64{101, 102}, clusterIDs)
		require.Empty(t, crdClusterIDs)
		return []entity.VMStorageSummary{{
			ID: 201, DbmClusterID: 101, BkBizID: 10, ClusterName: "vm-a",
			K8sClusterName: "bcs-a", Namespace: "ns-a", VMStorageReplicas: 3,
			StorageEntryEnabled: true,
		}}, nil
	}}
	w := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(w)
	ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/vm-storage/batch",
		strings.NewReader(`{"clusterIds":[101,102]}`))
	ctx.Request.Header.Set("Content-Type", "application/json")
	NewClusterController(stub).BatchGetVMStorageSummariesByClusterIDs(ctx)

	require.Equal(t, http.StatusOK, w.Code)
	require.JSONEq(t, `{
		"result":true,"code":200,"message":"success","error":null,
		"data":[{
			"id":201,"dbmClusterId":101,"bkBizId":10,"clusterName":"vm-a",
			"k8sClusterName":"bcs-a","namespace":"ns-a","vmstorageReplicas":3,
			"storageEntryEnabled":true,"storageEntryNodes":["vip.example.com:8000"]
		}]
	}`, w.Body.String())
}

func TestBatchGetVMStorageSummariesByClusterIDsLimit(t *testing.T) {
	ids := make([]uint64, request.MaxBatchClusterIDs+1)
	for idx := range ids {
		ids[idx] = uint64(idx + 1)
	}
	body, err := json.Marshal(request.BatchGetVMStorageRequest{ClusterIDs: ids})
	require.NoError(t, err)
	called := false
	stub := &batchClusterProviderStub{findVM: func([]uint64, []uint64) ([]entity.VMStorageSummary, error) {
		called = true
		return nil, nil
	}}
	w := httptest.NewRecorder()
	ctx, _ := gin.CreateTestContext(w)
	ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/vm-storage/batch",
		strings.NewReader(string(body)))
	ctx.Request.Header.Set("Content-Type", "application/json")
	NewClusterController(stub).BatchGetVMStorageSummariesByClusterIDs(ctx)

	require.False(t, called)
	var result struct {
		Result bool                `json:"result"`
		Code   dbserrors.ErrorCode `json:"code"`
	}
	require.NoError(t, json.Unmarshal(w.Body.Bytes(), &result))
	require.Equal(t, dbserrors.ParameterInvalidError, result.Code)
	require.False(t, result.Result)
}

type vmStorageProviderStub struct {
	provider.K8sCrdClusterProvider
}

func (p *vmStorageProviderStub) FindVMStorageSummaries(ids, crdIDs []uint64) ([]entity.VMStorageSummary, error) {
	if len(crdIDs) > 0 {
		return []entity.VMStorageSummary{{ID: crdIDs[0]}}, nil
	}
	return []entity.VMStorageSummary{{DbmClusterID: ids[0]}}, nil
}

func TestBatchGetVMStorageSummaries(t *testing.T) {
	for _, tt := range []struct {
		body string
		want entity.VMStorageSummary
	}{
		{`{"clusterIds":[333],"vmStorageOnly":true}`, entity.VMStorageSummary{DbmClusterID: 333}},
		{`{"crdClusterIds":[222],"vmStorageOnly":true}`, entity.VMStorageSummary{ID: 222}},
		{`{"crdClusterIds":[222]}`, entity.VMStorageSummary{}},
		{`{"vmStorageOnly":true}`, entity.VMStorageSummary{}},
		{`{"vmStorageOnly":true,"crdClusterIds":[0]}`, entity.VMStorageSummary{}},
		{`{"vmStorageOnly":true,"crdClusterIds":[222],"clusterIds":[333]}`, entity.VMStorageSummary{}},
	} {
		t.Run(tt.body, func(t *testing.T) {
			w := httptest.NewRecorder()
			ctx, _ := gin.CreateTestContext(w)
			ctx.Request = httptest.NewRequest(http.MethodPost, "/metadata/cluster/dbm/batch", strings.NewReader(tt.body))
			NewClusterController(&vmStorageProviderStub{}).BatchGetClusterInfoByClusterIDs(ctx)
			var result struct {
				Code dbserrors.ErrorCode       `json:"code"`
				Data []entity.VMStorageSummary `json:"data"`
			}
			require.NoError(t, json.Unmarshal(w.Body.Bytes(), &result))
			if tt.want == (entity.VMStorageSummary{}) {
				require.Equal(t, dbserrors.ParameterInvalidError, result.Code)
				return
			}
			require.Equal(t, []entity.VMStorageSummary{tt.want}, result.Data)
		})
	}
}
