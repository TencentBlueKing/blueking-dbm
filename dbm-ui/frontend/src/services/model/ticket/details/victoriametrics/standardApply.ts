import type { DetailBase } from '../common';

/**
 * VictoriaMetrics 标准集群部署
 */
export interface StandardApply extends DetailBase {
  bk_biz_name: string;
  bk_cloud_id: number;
  bk_cloud_region: string;
  city_code: string;
  city_name: string; // 展示字段
  cluster_alias: string;
  cluster_name: string;
  cluster_type: string;
  component_list: [
    {
      component_name: 'vminsert';
      replicas: number;
      request_cpu: string;
      request_memory: string;
      version: string;
    },
    {
      component_name: 'vmselect';
      replicas: number;
      request_cpu: string;
      request_memory: string;
      version: string;
    },
    {
      component_name: 'vmstorage';
      replicas: number;
      request_cpu: string;
      request_memory: string;
      storage: string;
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
}
