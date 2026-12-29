import dayjs from 'dayjs';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { queryDirtyMachineAttrs } from '@services/source/dbbase';

import { getCloudRegionNameDisplay, getCloudZoneName, specialOptionLabelMap, SpecialOptions } from '@common/const';
import { ipPort, ipv4, isValidIpOrIpPortSearchValue } from '@common/regex';

import { type Props as QuickSearchProps } from '@components/db-quick-search/bk-quick-search/Index.vue';

const dirtyMachineAttrs = ['bk_cloud_zone', 'city', 'os_name', 'sub_zone', 'device_class', 'bk_cloud_region'] as const;

export const useQuickSearch = (
  pool: ComputedRef<NonNullable<ServiceParameters<typeof queryDirtyMachineAttrs>['pool']>>,
) => {
  const { t } = useI18n();

  const quickSearchValue = ref<Record<string, string>>({});
  const isSearching = computed(() => Object.keys(quickSearchValue.value).length > 0);

  const getDirtyMachineAttrs = (
    attr: (typeof dirtyMachineAttrs)[number],
    currentPool: NonNullable<ServiceParameters<typeof queryDirtyMachineAttrs>['pool']>,
  ) => {
    return queryDirtyMachineAttrs({
      // 列表按「待我处理」过滤，筛选项也只取待办主机的属性，与列筛选 useColumnFilter 保持一致，
      // 否则下拉里会出现大量不可能出现在列表中的选项，选中后列表恒为空
      is_todo: true,
      machine_attrs: dirtyMachineAttrs.join(','),
      pool: currentPool,
    }).then((data) => {
      // 待办主机为空时后端不返回该属性键，兜底空数组
      const getLabel = (item: { text: string; value: string }) => {
        if (attr === 'bk_cloud_region') {
          return getCloudRegionNameDisplay(item.value) || item.text;
        }
        if (attr === 'bk_cloud_zone') {
          return getCloudZoneName(item.value) || item.text;
        }

        return item.text;
      };

      const formatList = (data[attr] || []).map((item) => ({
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

  const quickSearchData = computed(() => {
    // 读取 pool 让配置在切换待办池时重建，remoteImmediate 随 remoteMethod 变化重新预取
    const currentPool = pool.value;
    return [
      {
        id: 'ips',
        name: 'IP',
        type: 'multiple-input',
        validator: isValidIpOrIpPortSearchValue,
      },
      {
        id: 'city',
        name: t('地域'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('bk_cloud_region'),
        type: 'multiple',
      },
      {
        id: 'city',
        name: t('城市'),
        remoteMethod: () => getDirtyMachineAttrs('city', currentPool),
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
        remoteMethod: () => getDirtyMachineAttrs('sub_zone', currentPool),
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
        remoteMethod: () => getDirtyMachineAttrs('os_name', currentPool),
        type: 'multiple',
      },
      {
        id: 'device_class',
        name: t('机型'),
        remoteImmediate: true,
        remoteMethod: () => getDirtyMachineAttrs('device_class', currentPool),
        type: 'multiple',
      },
      {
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
    ] as QuickSearchProps['data'];
  });

  return {
    isSearching,
    quickSearchData,
    quickSearchValue,
  };
};
