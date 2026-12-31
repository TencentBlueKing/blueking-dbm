// Package cleanup 按存储类型分派集群下架时的专属元数据清理。
package cleanup

import (
	"fmt"
	commentity "k8s-dbs/common/entity"
	coreconst "k8s-dbs/core/constant"
	metaentity "k8s-dbs/metadata/entity"
)

// CleanerFunc 清理存储专属元数据，重复调用应当幂等。
type CleanerFunc func(ctx *commentity.DbsContext, cluster *metaentity.K8sCrdClusterEntity) error

// Registry 在构建 ClusterProvider 时装配，运行期间只读。
type Registry map[coreconst.StorageAddonType]CleanerFunc

// Clean 执行当前存储的清理策略，未注册的存储无需额外清理。
func (r Registry) Clean(ctx *commentity.DbsContext, cluster *metaentity.K8sCrdClusterEntity) error {
	addonType := coreconst.StorageAddonType(cluster.AddonInfo.AddonType)
	cleaner, ok := r[addonType]
	if !ok {
		return nil
	}
	if err := cleaner(ctx, cluster); err != nil {
		return fmt.Errorf("清理 %s 集群 %d 专属元数据失败: %w", addonType, cluster.ID, err)
	}
	return nil
}
