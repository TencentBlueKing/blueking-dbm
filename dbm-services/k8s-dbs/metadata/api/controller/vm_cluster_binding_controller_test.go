package controller

import (
	"encoding/json"
	"errors"
	"fmt"
	commentity "k8s-dbs/common/entity"
	dbserrors "k8s-dbs/errors"
	metaentity "k8s-dbs/metadata/entity"
	"k8s-dbs/metadata/provider"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
)

type vmBindingProviderStub struct {
	provider.VMClusterBindingProvider
	create func(*commentity.DbsContext, *metaentity.VMClusterBindingEntity) (*metaentity.VMClusterBindingEntity, error)
	unbind func(uint64, uint64) (uint64, error)
	list   func(*metaentity.VMClusterBindingQueryParams, *commentity.Pagination) (
		[]*metaentity.VMClusterBindingEntity, uint64, error)
}

func (s *vmBindingProviderStub) CreateBinding(ctx *commentity.DbsContext, e *metaentity.VMClusterBindingEntity) (
	*metaentity.VMClusterBindingEntity, error,
) {
	return s.create(ctx, e)
}

func (s *vmBindingProviderStub) Unbind(a, b uint64) (uint64, error) { return s.unbind(a, b) }

func (s *vmBindingProviderStub) ListBindings(p *metaentity.VMClusterBindingQueryParams, page *commentity.Pagination) (
	[]*metaentity.VMClusterBindingEntity, uint64, error,
) {
	return s.list(p, page)
}

type vmBindingAPIResult struct {
	Result bool                `json:"result"`
	Code   dbserrors.ErrorCode `json:"code"`
	Data   json.RawMessage     `json:"data"`
}

func callVMBindingAPI(t *testing.T, p provider.VMClusterBindingProvider, method, suffix, body string) vmBindingAPIResult {
	t.Helper()
	c := NewVMClusterBindingController(p)
	engine := gin.New()
	group := engine.Group("/v4/dbs/metadata/vm_cluster_binding")
	group.POST("", c.CreateBinding)
	group.POST("/unbind", c.Unbind)
	group.GET("", c.ListBindings)
	w := httptest.NewRecorder()
	req := httptest.NewRequest(method, "/v4/dbs/metadata/vm_cluster_binding"+suffix, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	engine.ServeHTTP(w, req)
	require.Equal(t, http.StatusOK, w.Code)
	var result vmBindingAPIResult
	require.NoError(t, json.Unmarshal(w.Body.Bytes(), &result), w.Body.String())
	return result
}

func TestVMClusterBindingUnbindJSON(t *testing.T) {
	for _, rows := range []uint64{0, 1} {
		t.Run(fmt.Sprintf("rows_%d", rows), func(t *testing.T) {
			stub := &vmBindingProviderStub{unbind: func(a, b uint64) (uint64, error) {
				require.Equal(t, uint64(1), a)
				require.Equal(t, uint64(2), b)
				return rows, nil
			}}
			result := callVMBindingAPI(t, stub, http.MethodPost, "/unbind",
				`{"selectClusterId":1,"storageClusterId":2}`)
			require.True(t, result.Result)
			require.Equal(t, dbserrors.ErrorCode(http.StatusOK), result.Code)
			require.JSONEq(t, fmt.Sprintf(`{"rows":%d}`, rows), string(result.Data))
		})
	}
}

func TestVMClusterBindingUnbindInvalid(t *testing.T) {
	for _, body := range []string{
		"", "{", `{"selectClusterId":1}`, `{"storageClusterId":2}`,
		`{"selectClusterId":0,"storageClusterId":2}`,
		`{"selectClusterId":9223372036854775808,"storageClusterId":2}`,
	} {
		t.Run(body, func(t *testing.T) {
			result := callVMBindingAPI(t, &vmBindingProviderStub{}, http.MethodPost,
				"/unbind?selectClusterId=1&storageClusterId=2", body)
			require.False(t, result.Result)
			require.Equal(t, dbserrors.ParameterInvalidError, result.Code)
		})
	}
}

func TestVMClusterBindingCreateJSON(t *testing.T) {
	called := false
	stub := &vmBindingProviderStub{create: func(ctx *commentity.DbsContext, e *metaentity.VMClusterBindingEntity) (
		*metaentity.VMClusterBindingEntity, error,
	) {
		called = true
		require.Equal(t, "operator", ctx.BkAdditional.BkUserName)
		require.Equal(t, uint64(1), e.SelectClusterID)
		require.Equal(t, uint64(2), e.StorageClusterID)
		require.Zero(t, e.ID)
		require.Empty(t, e.CreatedBy)
		e.ID, e.CreatedBy, e.UpdatedBy = 3, "operator", "operator"
		return e, nil
	}}
	body := `{"selectClusterId":1,"storageClusterId":2,"bk_username":"operator","id":999,"createdBy":"forged"}`
	result := callVMBindingAPI(t, stub, http.MethodPost, "", body)
	require.True(t, called)
	require.True(t, result.Result)
	var data metaentity.VMClusterBindingEntity
	require.NoError(t, json.Unmarshal(result.Data, &data))
	require.Equal(t, uint64(3), data.ID)
	require.Equal(t, "operator", data.CreatedBy)
}

func TestVMClusterBindingCreateInvalid(t *testing.T) {
	for _, body := range []string{
		`{"selectClusterId":1,"storageClusterId":2}`,
		`{"selectClusterId":1,"storageClusterId":2,"bk_username":"   "}`,
	} {
		t.Run(body, func(t *testing.T) {
			result := callVMBindingAPI(t, &vmBindingProviderStub{}, http.MethodPost, "", body)
			require.False(t, result.Result)
			require.Equal(t, dbserrors.ParameterInvalidError, result.Code)
		})
	}
}

func TestVMClusterBindingListQuery(t *testing.T) {
	for _, tc := range []struct {
		query               string
		selectID, storageID uint64
		page, limit         int
	}{
		{"?selectClusterId=1", 1, 0, 1, 10},
		{"?storageClusterId=2&page=2&limit=3", 0, 2, 2, 3},
		{"?selectClusterId=1&storageClusterId=2&limit=999", 1, 2, 1, 100},
	} {
		t.Run(tc.query, func(t *testing.T) {
			stub := &vmBindingProviderStub{list: func(p *metaentity.VMClusterBindingQueryParams, page *commentity.Pagination) (
				[]*metaentity.VMClusterBindingEntity, uint64, error,
			) {
				if tc.selectID == 0 {
					require.Nil(t, p.SelectClusterID)
				} else {
					require.Equal(t, tc.selectID, *p.SelectClusterID)
				}
				if tc.storageID == 0 {
					require.Nil(t, p.StorageClusterID)
				} else {
					require.Equal(t, tc.storageID, *p.StorageClusterID)
				}
				require.Equal(t, &commentity.Pagination{Page: tc.page, Limit: tc.limit}, page)
				return []*metaentity.VMClusterBindingEntity{}, 7, nil
			}}
			result := callVMBindingAPI(t, stub, http.MethodGet, tc.query, "")
			require.True(t, result.Result)
			require.JSONEq(t, `{"count":7,"result":[]}`, string(result.Data))
		})
	}
}

func TestVMClusterBindingListInvalid(t *testing.T) {
	for _, query := range []string{
		"", "?selectClusterId=0&storageClusterId=2", "?selectClusterId=abc",
		"?selectClusterId=1&page=0", "?selectClusterId=1&limit=abc",
		"?selectClusterId=1&page=9223372036854775807&limit=100",
	} {
		t.Run(query, func(t *testing.T) {
			result := callVMBindingAPI(t, &vmBindingProviderStub{}, http.MethodGet, query, "")
			require.False(t, result.Result)
			require.Equal(t, dbserrors.ParameterInvalidError, result.Code)
		})
	}
}

func TestVMClusterBindingUnbindError(t *testing.T) {
	stub := &vmBindingProviderStub{unbind: func(uint64, uint64) (uint64, error) {
		return 0, errors.New("database unavailable")
	}}
	result := callVMBindingAPI(t, stub, http.MethodPost, "/unbind",
		`{"selectClusterId":1,"storageClusterId":2}`)
	require.False(t, result.Result)
	require.Equal(t, dbserrors.DeleteMetaDataError, result.Code)
}
