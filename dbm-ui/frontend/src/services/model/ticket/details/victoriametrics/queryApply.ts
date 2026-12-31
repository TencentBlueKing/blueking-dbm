import type { DetailBase, DetailClusters } from '../common';

/**
 * VictoriaMetrics 查询集群部署
 */
export interface QueryApply extends DetailBase {
  bk_biz_name: string;
  bk_cloud_id: number;
  bk_cloud_region: string;
  city_code: string;
  city_name: string; // 展示字段
  cluster_alias: string;
  cluster_name: string;
  cluster_type: string;
  clusters?: DetailClusters;
  component_list: [
    {
      component_name: 'vmselect';
      /** 前端不再传，由后端生成并返回；历史单据详情也通过此字段展示 */
      env: {
        EXTRA_ARGS: {
          storageNode: string;
        };
      };
      replicas: number;
      request_cpu: string;
      request_memory: string;
      version: string;
    },
  ];
  created_by: string;
  creator: string;
  db_app_abbr: string;
  db_version: string; // 小版本
  is_public?: boolean; // 部署类型，true=共享集群；false=独占集群，历史单据可能缺失
  k8s_cluster_name: string;
  major_version: string; // 大版本
  remark: string;
  /** 新单据必填；历史单据没有该字段，详情按 env 里的 storageNode 兼容展示 */
  storage_cluster_ids?: number[];
  /** 后端按单据保存的来源集群快照，顺序与 storage_cluster_ids 一致；历史单据可能为空 */
  storage_clusters?: {
    cluster_name: string;
    id: number;
  }[];
}
