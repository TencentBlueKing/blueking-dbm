package cleanup

import (
	commentity "k8s-dbs/common/entity"
	coreconst "k8s-dbs/core/constant"
	metaentity "k8s-dbs/metadata/entity"
)

// NewVMCleaner 仅在 VM 查询集群下架时解除其与存储集群的绑定。
func NewVMCleaner(deleteBySelectClusterID func(uint64) (uint64, error)) CleanerFunc {
	return func(_ *commentity.DbsContext, cluster *metaentity.K8sCrdClusterEntity) error {
		if cluster.TopoName != coreconst.VMQueryTopo {
			return nil
		}
		_, err := deleteBySelectClusterID(cluster.ID)
		return err
	}
}
