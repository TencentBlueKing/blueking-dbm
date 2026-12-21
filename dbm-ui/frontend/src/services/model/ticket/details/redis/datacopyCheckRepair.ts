import type { DetailBase, DetailClusters } from '../common';

export interface DatacopyCheckRepair extends DetailBase {
  check_stop_time?: string; // 校验终止时间（历史单据兼容字段，新单据不再提交）
  clusters: DetailClusters;
  data_repair_enabled?: boolean; // 是否修复数据（历史单据兼容字段，新单据不再提交）
  execute_mode: string;
  infos: [
    {
      bill_id: number; // 关联的(数据复制)单据ID
      dst_cluster: string; // 目的集群,来自于数据复制记录
      dts_copy_type?: string; // 复制方向，由后端返回用于克隆回填（历史单据可能缺失）
      key_black_regex: string; // 排除key
      key_white_regex: string; // 包含key
      src_cluster: string; // 源集群,来自于数据复制记录
    },
  ];
  keep_check_and_repair?: boolean; // 是否一直保持校验（历史单据兼容字段，新单据不再提交）
  repair_mode?: string; // 数据修复模式（历史单据兼容字段，新单据不再提交）
  specified_execution_time: string; // 定时执行,指定执行时间
}
