import type { ApplySpecInfo, DetailBase } from '../common';

export interface HaApply extends DetailBase {
  apply_clb?: boolean;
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
    slave: string;
    tags: Record<string, string>[];
  }[];
  inst_num: number;
  ip_source: string;
  nodes: {
    backend?: { bk_cloud_id: number; bk_host_id: number; ip: string }[];
    backend_group?: {
      master: { bk_cloud_id: number; bk_host_id: number; ip: string };
      slave: { bk_cloud_id: number; bk_host_id: number; ip: string };
    }[];
    proxy?: { bk_cloud_id: number; bk_host_id: number; ip: string }[];
  };
  resource_spec: {
    backend?: ApplySpecInfo;
    backend_group?: ApplySpecInfo;
    proxy?: ApplySpecInfo;
  };
  spec: string;
  spec_display: string;
  start_mysql_port: number;
  start_proxy_port: number;
}
