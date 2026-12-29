import dayjs from 'dayjs';
import _ from 'lodash';
import { computed, markRaw, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { getClusterStateSchema } from '@services/source/clusterState';
import { queryBizClusterAttrs } from '@services/source/dbbase';
import { listTag } from '@services/source/tag';
import { getUserList } from '@services/source/user';

import { clusterTypeInfos, ClusterTypes, getCloudRegionNameDisplay } from '@common/const';
import {
  domainPort,
  domainRegex,
  ipPort,
  ipv4,
  isValidDomainSearchValue,
  isValidIntegerSearchValue,
  isValidIpOrIpPortSearchValue,
} from '@common/regex';

import ClusterStatePanel from '@components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/components/ClusterStatePanel.vue';
import ClusterTagPanel from '@components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/components/ClusterTagPanel.vue';
import { type Props as QuickSearchProps } from '@components/db-quick-search/bk-quick-search/Index.vue';

import {
  clusterStateSupportedTypes,
  decodeClusterStateFilterKey,
  getClusterStateFilterCascaderList,
  getClusterStateFilterFields,
} from './useClusterStateSchema';

const clusterAttrs = [
  'bk_cloud_id',
  'bk_cloud_region',
  'db_module_id',
  'major_version',
  'region',
  'time_zone',
  'disaster_tolerance_level',
] as const;

export const useClusterQuickSearch = (cluster_type: ClusterTypes | ClusterTypes[]) => {
  const { t } = useI18n();

  const searchValue = ref<Record<string, string>>({});
  const isSearching = computed(() => Object.keys(searchValue.value).length > 0);

  // 多集群类型列表取首个类型请求 schema；Redis 列表内各架构使用同一份字段定义
  const clusterStateClusterType = Array.isArray(cluster_type) ? cluster_type[0] : cluster_type;
  const isClusterStateSupported = (Array.isArray(cluster_type) ? cluster_type : [cluster_type]).every((item) =>
    clusterStateSupportedTypes.includes(item),
  );
  // 运行概况字段 key 与名称的映射，用于按字段拆分的标签名「运行概况 › 字段名」
  const clusterStateFieldNameMap = ref<Record<string, string>>({});
  // 标签取值（tag_ids#id、tag_keys#key）与标签键的映射，用于按标签键拆分的标签名「标签 › 标签键」；
  // 拉取标签候选（打开面板、URL 回显）时写入，已选取值都经过这两处，渲染标签时映射已就绪
  const tagKeyMap = ref<Record<string, string>>({});

  const getClusterStateCascaderList = () =>
    getClusterStateSchema({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      cluster_type: clusterStateClusterType,
    }).then((schema) => {
      const fields = getClusterStateFilterFields(schema);
      clusterStateFieldNameMap.value = fields.reduce<Record<string, string>>(
        (result, field) => Object.assign(result, { [field.key]: field.name }),
        {},
      );
      return getClusterStateFilterCascaderList(fields);
    });

  if (isClusterStateSupported) {
    // 预取字段名，标签回显时可直接取到；接口带缓存，面板打开时不会重复请求
    getClusterStateCascaderList().catch(_.noop);
  }

  // 标签候选：父级为标签键（tag_keys#key，选中表示该键的任意值），子级为标签值（tag_ids#id）
  const getTagCascaderList = () =>
    listTag(
      {
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        limit: -1,
        offset: 0,
        type: 'cluster',
      },
      {
        cache: true,
      },
    ).then((data) => {
      const keyValueMap: Record<string, { label: string; value: string }[]> = {};
      const valueKeyMap: Record<string, string> = {};
      data.results.forEach((item) => {
        if (!keyValueMap[item.key]) {
          keyValueMap[item.key] = [];
          valueKeyMap[`tag_keys#${item.key}`] = item.key;
        }
        keyValueMap[item.key].push({
          label: item.value,
          value: `tag_ids#${item.id}`,
        });
        valueKeyMap[`tag_ids#${item.id}`] = item.key;
      });
      tagKeyMap.value = valueKeyMap;

      return Object.keys(keyValueMap).map((tagKey) => ({
        children: keyValueMap[tagKey],
        label: tagKey,
        value: `tag_keys#${tagKey}`,
      }));
    });

  // URL 回显用的候选：选中标签键（tag_keys#）表示该键的任意值，回显文案为「任意值」
  const getTagEchoList = () =>
    getTagCascaderList().then((list) =>
      list.map((item) => ({
        ...item,
        label: t('任意值'),
      })),
    );

  const getBizClusterAttrs = (attr: (typeof clusterAttrs)[number]) => {
    return queryBizClusterAttrs({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      cluster_attrs: clusterAttrs.join(','),
      cluster_type: cluster_type,
    }).then((data) => {
      const getLabel = (item: { text: string; value: string }) => {
        if (attr === 'bk_cloud_id') {
          return `${item.text}[${item.value}]`;
        }
        if (attr === 'bk_cloud_region') {
          return getCloudRegionNameDisplay(item.value) || item.text;
        }

        return item.text;
      };

      return data[attr].map((item) => ({
        label: getLabel(item),
        value: item.value,
      }));
    });
  };

  const quickSearchData = _.filter(
    [
      {
        description: t('单个值支持模糊搜索'),
        id: 'domain',
        name: t('访问入口（域名 / CLB / 北极星）'),
        type: 'multiple-input',
        validator: isValidDomainSearchValue,
      },

      {
        id: 'instance',
        name: t('实例（IP / IP:Port）'),
        type: 'multiple-input',
        validator: isValidIpOrIpPortSearchValue,
      },
      {
        id: 'cluster_ids',
        name: 'ID',
        type: 'multiple-input',
        validator: (value: string) => (isValidIntegerSearchValue(value) ? true : t('ID 只支持数字')),
      },
      // redis 专属过滤项(仅在 cluster_type 为 redis 集群时是数组时)
      Array.isArray(cluster_type) && {
        id: 'redis_cluster_type',
        list: cluster_type.map((redisClusterType) => ({
          label: clusterTypeInfos[redisClusterType].name,
          value: redisClusterType,
        })),
        name: t('架构类型'),
        type: 'multiple',
      },
      {
        // 标签键不能直接勾选，用「任意值」表示选中整个标签键，面板见 ClusterTagPanel
        component: markRaw(ClusterTagPanel),
        // 按标签键拆成多个标签，如「标签 › env」；标签名已带标签键，取值只显示标签值或「任意值」
        getValueGroupName: (value: { label: string; value: string | number }) => tagKeyMap.value[value.value] || '',
        id: 'tag',
        name: t('标签'),
        props: {
          getTagList: getTagCascaderList,
        },
        // 面板自行取候选；这里的候选用于 URL 回显还原文案和顶部输入建议匹配
        remoteImmediate: true,
        remoteMethod: getTagEchoList,
        type: 'multiple-cascader',
      },
      {
        description: t('单个值支持模糊搜索'),
        id: 'name',
        name: t('集群标识（集群名称 / 别名）'),
        type: 'input',
        validator: (value: string) => {
          // 排除IP和IP:Port和域名和域名:Port
          return !ipPort.test(value) && !ipv4.test(value) && !domainRegex.test(value) && !domainPort.test(value);
        },
      },
      !Array.isArray(cluster_type) &&
        [
          ClusterTypes.RIAK,
          ClusterTypes.SQLSERVER_HA,
          ClusterTypes.SQLSERVER_SINGLE,
          ClusterTypes.TENDBCLUSTER,
          ClusterTypes.TENDBHA,
          ClusterTypes.TENDBSINGLE,
        ].includes(cluster_type) && {
          id: 'db_module_id',
          name: t('模块'),
          remoteImmediate: true,
          remoteMethod: () => getBizClusterAttrs('db_module_id'),
          type: 'multiple',
        },
      // 接入运行概况的集群类型去掉原「状态」条件，状态筛选统一走「运行概况」（产品 2026-11-17 需求备注）
      !isClusterStateSupported && {
        id: 'status',
        list: [
          {
            label: t('正常'),
            value: 'normal',
          },
          {
            label: t('异常'),
            value: 'abnormal',
          },
        ],
        name: t('状态'),
        type: 'multiple',
      },
      isClusterStateSupported && {
        component: markRaw(ClusterStatePanel),
        // 按字段拆成多个标签，如「运行概况 › 集群阶段」「运行概况 › 集群状态」
        getValueGroupName: (value: { label: string; value: string | number }) => {
          const fieldKey = decodeClusterStateFilterKey(value.value);
          return clusterStateFieldNameMap.value[fieldKey] || fieldKey;
        },
        id: 'cluster_state',
        name: t('运行概况'),
        props: {
          clusterType: clusterStateClusterType,
        },
        // 面板自行取字段；这里的候选用于 URL 回显还原文案和顶部输入建议匹配
        remoteImmediate: true,
        remoteMethod: getClusterStateCascaderList,
        type: 'multiple-cascader',
      },
      {
        id: 'major_version',
        name: t('版本'),
        remoteImmediate: true,
        remoteMethod: () => getBizClusterAttrs('major_version'),
        type: 'multiple',
      },
      (Array.isArray(cluster_type) || !cluster_type.includes('k8s')) && {
        id: 'disaster_tolerance_level',
        name: t('容灾要求'),
        remoteImmediate: true,
        remoteMethod: () => getBizClusterAttrs('disaster_tolerance_level'),
        type: 'multiple',
      },
      {
        id: 'bk_cloud_region',
        name: t('地域'),
        remoteImmediate: true,
        remoteMethod: () => getBizClusterAttrs('bk_cloud_region'),
        type: 'multiple',
      },
      {
        id: 'region',
        name: t('城市'),
        remoteMethod: () => getBizClusterAttrs('region'),
        type: 'multiple',
      },
      (Array.isArray(cluster_type) || !cluster_type.includes('k8s')) && {
        id: 'bk_cloud_id',
        name: t('管控区域'),
        remoteImmediate: true,
        remoteMethod: () => getBizClusterAttrs('bk_cloud_id'),
        type: 'multiple',
      },
      {
        id: 'time_zone',
        name: t('时区'),
        remoteImmediate: true,
        remoteMethod: () => getBizClusterAttrs('time_zone'),
        type: 'multiple',
      },
      {
        id: 'creator',
        name: t('创建人'),
        remoteMethod: (params: { defaultValue?: string; keyword?: string }) => {
          const requestParams = {};
          if (params.defaultValue) {
            Object.assign(requestParams, { exact_lookups: params.defaultValue });
          }
          if (params.keyword) {
            Object.assign(requestParams, { fuzzy_lookups: params.keyword });
          }

          return getUserList(requestParams).then((data) =>
            data.results.map((item) => ({
              label: `${item.username} (${item.display_name})`,
              value: item.username,
            })),
          );
        },
        remoteSearch: true,
        type: 'multiple',
      },
      {
        id: 'create_at',
        name: t('部署时间'),
        props: {
          shortcuts: [
            {
              text: t('近 1 小时'),
              value: () => [dayjs().subtract(1, 'hour').toDate(), dayjs().toDate()],
            },
            {
              text: t('近 12 小时'),
              value: () => [dayjs().subtract(12, 'hour').toDate(), dayjs().toDate()],
            },
            {
              text: t('今天'),
              value: () => [dayjs().startOf('day').toDate(), dayjs().endOf('day').toDate()],
            },
            {
              text: t('近 7 天'),
              value: () => [dayjs().subtract(6, 'day').startOf('day').toDate(), dayjs().endOf('day').toDate()],
            },
            {
              text: t('近 1 个月'),
              value: () => [dayjs().subtract(1, 'month').startOf('day').toDate(), dayjs().endOf('day').toDate()],
            },
            {
              text: t('近 3 个月'),
              value: () => [dayjs().subtract(3, 'month').startOf('day').toDate(), dayjs().endOf('day').toDate()],
            },
            {
              text: t('近 6 个月'),
              value: () => [dayjs().subtract(6, 'month').startOf('day').toDate(), dayjs().endOf('day').toDate()],
            },
          ],
        },
        type: 'datetime-range',
      },
    ],
    (item) => item,
  ) as QuickSearchProps['data'];

  return {
    isSearching,
    quickSearchData,
    searchValue,
  };
};
