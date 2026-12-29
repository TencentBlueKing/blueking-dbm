import dayjs from 'dayjs';
import _ from 'lodash';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import FaultOrRecycleMachineModel from '@services/model/db-resource/FaultOrRecycleMachine';
import { queryDirtyMachineAttrs } from '@services/source/dbbase';
import { getUserList } from '@services/source/user';

import { getCloudRegionNameDisplay, getCloudZoneName, specialOptionLabelMap, SpecialOptions } from '@common/const';
import { ipPort, ipv4, isValidIpOrIpPortSearchValue } from '@common/regex';

import { type Props as QuickSearchProps } from '@components/db-quick-search/bk-quick-search/Index.vue';

const dirtyMachineAttrs = ['bk_cloud_zone', 'city', 'os_name', 'sub_zone', 'device_class', 'bk_cloud_region'] as const;

export const useQuickSearch = (pool?: ServiceParameters<typeof queryDirtyMachineAttrs>['pool']) => {
  const { t } = useI18n();

  const quickSearchValue = ref<Record<string, string>>({});
  const isSearching = computed(() => Object.keys(quickSearchValue.value).length > 0);

  const getDirtyMachineAttrs = (attr: (typeof dirtyMachineAttrs)[number]) => {
    return queryDirtyMachineAttrs({
      machine_attrs: dirtyMachineAttrs.join(','),
      pool,
    }).then((data) => {
      const getLabel = (item: { text: string; value: string }) => {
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

      if (dirtyMachineAttrs.includes(attr)) {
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

  const quickSearchData = _.filter(
    [
      {
        id: 'ips',
        name: 'IP',
        type: 'multiple-input',
        validator: isValidIpOrIpPortSearchValue,
      },
      !pool && {
        id: 'pool',
        list: Object.entries(FaultOrRecycleMachineModel.poolTextMap).map(([key, value]) => ({
          label: value,
          value: key,
        })),
        name: t('所属池'),
        type: 'multiple',
      },
      {
        id: 'bk_cloud_region',
        name: t('地域'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('bk_cloud_region'),
        type: 'multiple',
      },
      {
        id: 'city',
        name: t('城市'),
        remoteMethod: () => getDirtyMachineAttrs('city'),
        type: 'multiple',
      },
      {
        id: 'bk_cloud_zone',
        name: t('可用区'),
        remoteMethod: () => getDirtyMachineAttrs('bk_cloud_zone'),
        type: 'multiple',
      },
      {
        id: 'sub_zone',
        name: t('园区'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('sub_zone'),
        type: 'multiple',
      },
      {
        id: 'rack_id',
        name: t('机架'),
        type: 'multiple-input',
        validator: (value: string) => {
          return !ipPort.test(value) && !ipv4.test(value);
        },
      },
      {
        id: 'os_name',
        name: t('操作系统'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('os_name'),
        type: 'multiple',
      },
      {
        id: 'device_class',
        name: t('机型'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('device_class'),
        type: 'multiple',
      },
      pool && {
        id: 'update_at',
        name: t('转入时间'),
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
      pool && {
        id: 'updater',
        name: t('转入人'),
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
    ],
    (item) => item,
  ) as QuickSearchProps['data'];

  return {
    isSearching,
    quickSearchData,
    quickSearchValue,
  };
};
