import _ from 'lodash';
import { watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';

import { queryBizMachineAttrs } from '@services/source/dbbase';

import { useUrlSearch } from '@hooks';

import {
  ClusterTypes,
  getCloudRegionNameDisplay,
  getCloudZoneName,
  specialOptionLabelMap,
  SpecialOptions,
} from '@common/const';
import { isValidIpv4SearchValue } from '@common/regex';

import { parseQueryMemo } from '@utils';

import { URL_HOST_MEMO_KEY } from '../constants';

const machineAttrs = [
  'bk_city_id',
  'bk_sub_zone',
  'bk_os_name',
  'bk_cloud_zone',
  'spec_id',
  'bk_cloud_region',
  'instance_role',
  'bk_svr_device_cls_name',
] as const;

const quickSearchValue = ref<Record<string, any>>({});

export const useHostSearchSelect = (
  clusterType: ClusterTypes,
  options: {
    clusterId: number;
    serviceHandler: () => void;
  },
) => {
  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();
  const { getSearchParams } = useUrlSearch();

  const getBizMachineAttrs = (attr: (typeof machineAttrs)[number]) => {
    return queryBizMachineAttrs({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      cluster_id: options.clusterId,
      cluster_type: clusterType,
      machine_attrs: machineAttrs.join(','),
    }).then((data) => {
      const getLabel = (item: { text: string; value: string }) => {
        if (attr === 'spec_id') {
          return `${item.text} [${item.value}]`;
        }
        if (attr === 'bk_cloud_region') {
          return getCloudRegionNameDisplay(item.value) || item.text;
        }
        if (attr === 'bk_cloud_zone') {
          return getCloudZoneName(item.value) || item.text;
        }

        return item.text;
      };

      const formatList = data[attr].map((item) => ({
        label: getLabel(item),
        value: item.value,
      }));

      if (['bk_city_id', 'bk_cloud_region', 'bk_os_name', 'bk_sub_zone', 'bk_svr_device_cls_name'].includes(attr)) {
        const filterList = formatList.filter((item) => item.value !== null && item.value !== '');
        if (filterList.length !== formatList.length) {
          return filterList.concat({
            label: specialOptionLabelMap[SpecialOptions.EMPTY],
            value: SpecialOptions.EMPTY,
          });
        }
        return filterList;
      }

      return formatList;
    });
  };

  const quickSearchData = [
    {
      id: 'ip',
      name: 'IP',
      type: 'multiple-input' as const,
      validator: (value: string) => (isValidIpv4SearchValue(value) ? true : t('格式错误')),
    },
    {
      id: 'instance_role',
      name: t('部署角色'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('instance_role'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_cloud_region',
      name: t('地域'),
      remoteMethod: () => getBizMachineAttrs('bk_cloud_region'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_city_id',
      name: t('城市'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('bk_city_id'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_cloud_zone',
      name: t('可用区'),
      remoteMethod: () => getBizMachineAttrs('bk_cloud_zone'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_sub_zone',
      name: t('园区'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('bk_sub_zone'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_os_name',
      name: t('操作系统'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('bk_os_name'),
      type: 'multiple' as const,
    },
    {
      id: 'spec_id',
      name: t('绑定规格'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('spec_id'),
      type: 'multiple' as const,
    },
    {
      id: 'bk_svr_device_cls_name',
      name: t('机型'),
      remoteImmediate: true,
      remoteMethod: () => getBizMachineAttrs('bk_svr_device_cls_name'),
      type: 'multiple' as const,
    },
  ];

  const initQuickSearchValue = () => {
    quickSearchValue.value = parseQueryMemo(route.query[URL_HOST_MEMO_KEY]);
  };
  initQuickSearchValue();

  watch(
    quickSearchValue,
    _.debounce(() => {
      options.serviceHandler();
      router.replace({
        query: {
          ...getSearchParams(),
          [URL_HOST_MEMO_KEY]: encodeURIComponent(JSON.stringify(quickSearchValue.value)),
        },
      });
    }, 200),
    {
      // 搜索条件为空时 DbQuickSearch 首次回显的值与 quickSearchValue 相等，不会回写触发本 watch，首屏数据靠 immediate 拉取
      immediate: true,
    },
  );

  return {
    initQuickSearchValue,
    quickSearchData,
    quickSearchValue,
  };
};
