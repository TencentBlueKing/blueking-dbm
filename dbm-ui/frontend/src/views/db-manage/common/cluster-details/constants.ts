import { ClusterTypes } from '@common/const';

export const URL_CLUSTER_DETAIL_MEMO_KEY = '__cluster_detail_panel__';

// 打开详情后滚动定位到的分组，如「运行概况」
export const URL_CLUSTER_DETAIL_ANCHOR_KEY = '__cluster_detail_anchor__';

// 基本信息 Tab 中「运行概况」分组的锚点值
export const CLUSTER_DETAIL_ANCHOR_CLUSTER_STATE = 'clusterState';

export const URL_HOST_MEMO_KEY = '__host_payload__';

export const URL_INSTANCE_MEMO_KEY = '__instance_payload__';

export const URL_RECORD_MEMO_KEY = '__record_payload__';

export const URL_K8S_OPERATION_MEMO_KEY = '__record_payload__';

export const URL_CLUSTER_TOPO_VIEW_TYPE_KEY = '__cluster_topo_view_type__';

export const URL_PARAM_CONF_TAB_KEY = '__param_conf_tab__';

export const URL_HEALTH_REPORT_DATE_KEY = '__health_report_date__';

// 部分仪表盘暂时没数据，请求会报错，这些集群类型不请求监控视图
export const NO_MONITOR_VIEW_CLUSTER_TYPES: ClusterTypes[] = [
  ClusterTypes.ORACLE_PRIMARY_STANDBY,
  ClusterTypes.ORACLE_SINGLE_NONE,
];
