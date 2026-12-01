import type { ApplySpecInfo, DetailBase } from '../common';

export interface SingleApply extends DetailBase {
  bk_cloud_id: number;
  bk_cloud_name: string;
  charset: string;
  city_code: string;
  city_name: string;
  cluster_count: number;
  db_app_abbr: string;
  db_module_id: number;
  db_module_name: string;
  db_version: string;
  disaster_tolerance_level: string;
  domains: {
    key: string;
    master: string;
    tags: Record<string, string>[];
  }[];
  inst_num: number;
  ip_source: string;
  nodes?: {
    // 手动录入主机时提交的是 nodes.backend（申请页与后端 builder 均按此读写）
    backend: {
      bk_biz_id: number;
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
    }[];
  };
  resource_spec?: {
    backend: ApplySpecInfo;
  };
  spec: string;
  spec_display: string;
  start_mssql_port: number;
}
