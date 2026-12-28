import { useRoute, useRouter } from 'vue-router';

import { useUrlSearch } from '@hooks';

import { useUserProfile } from '@stores';

import { getClusterDetailPanel } from '@views/db-manage/common/cluster-details/cluster-detail-panel-store';
import {
  URL_CLUSTER_DETAIL_ANCHOR_KEY,
  URL_CLUSTER_DETAIL_MEMO_KEY,
  URL_CLUSTER_TOPO_VIEW_TYPE_KEY,
  URL_HEALTH_REPORT_DATE_KEY,
  URL_HOST_MEMO_KEY,
  URL_INSTANCE_MEMO_KEY,
  URL_K8S_OPERATION_MEMO_KEY,
  URL_PARAM_CONF_TAB_KEY,
  URL_RECORD_MEMO_KEY,
} from '@views/db-manage/common/cluster-details/constants';

const TABLE_VIEW_MODE_SETTING_KEY = 'CLUSTER_TABLE_VIEW_MODE';
const DETAIL_PANEL_FILTER_KEYS = [
  URL_HOST_MEMO_KEY,
  URL_INSTANCE_MEMO_KEY,
  URL_PARAM_CONF_TAB_KEY,
  URL_RECORD_MEMO_KEY,
  URL_K8S_OPERATION_MEMO_KEY,
  URL_HEALTH_REPORT_DATE_KEY,
  URL_CLUSTER_TOPO_VIEW_TYPE_KEY,
];

export default function (clusterDetailRouteName: string) {
  const route = useRoute();
  const router = useRouter();
  const { getSearchParams, removeSearchParam } = useUrlSearch();
  const userProfileStore = useUserProfile();

  const clusterId = ref(0);
  const isShowDetail = ref(false);

  /**
   * @param detailPanel 打开后激活的 Tab
   * @param anchor 打开后滚动定位的分组（URL_CLUSTER_DETAIL_ANCHOR_KEY 的值）
   */
  const goClusterDetail = (id: number, event: MouseEvent, detailPanel?: string, anchor?: string) => {
    const targetPanel = detailPanel || getClusterDetailPanel(route.name, id);
    if (event.ctrlKey || event.metaKey || userProfileStore.profile[TABLE_VIEW_MODE_SETTING_KEY] === 'jump') {
      const query: Record<string, string> = {};
      if (targetPanel) {
        query[URL_CLUSTER_DETAIL_MEMO_KEY] = targetPanel;
      }
      if (anchor) {
        query[URL_CLUSTER_DETAIL_ANCHOR_KEY] = anchor;
      }
      const { href } = router.resolve({
        name: clusterDetailRouteName,
        params: {
          clusterId: id,
        },
        query: Object.keys(query).length > 0 ? query : undefined,
      });
      window.open(href);
      return true;
    }

    const query = getSearchParams();
    DETAIL_PANEL_FILTER_KEYS.forEach((key) => {
      delete query[key];
    });
    if (targetPanel) {
      query[URL_CLUSTER_DETAIL_MEMO_KEY] = targetPanel;
    } else {
      // 未指定入口页签时清掉上一个集群的页签，由详情页从该集群的记忆或默认页签恢复
      delete query[URL_CLUSTER_DETAIL_MEMO_KEY];
    }
    if (anchor) {
      query[URL_CLUSTER_DETAIL_ANCHOR_KEY] = anchor;
    } else {
      // __xx__ 形式的参数会跨搜索保留，未指定定位时清掉上一次残留的锚点
      delete query[URL_CLUSTER_DETAIL_ANCHOR_KEY];
    }
    clusterId.value = id;
    isShowDetail.value = true;
    router.replace({
      params: {
        clusterId: id,
      },
      query,
    });
  };

  const clusterDetailClose = () => {
    clusterId.value = 0;
    isShowDetail.value = false;
    const query = removeSearchParam(
      [URL_CLUSTER_DETAIL_MEMO_KEY, URL_CLUSTER_DETAIL_ANCHOR_KEY, ...DETAIL_PANEL_FILTER_KEYS],
      false,
    );
    router.replace({
      params: {
        clusterId: 0,
      },
      query,
    });
  };

  onMounted(() => {
    if (Number(route.params.clusterId)) {
      clusterId.value = Number(route.params.clusterId);
      isShowDetail.value = true;
    }
  });

  return {
    clusterDetailClose,
    clusterId,
    goClusterDetail,
    showDetail: isShowDetail,
  };
}
