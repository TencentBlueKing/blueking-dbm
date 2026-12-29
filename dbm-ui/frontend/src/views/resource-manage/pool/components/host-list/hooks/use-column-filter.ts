/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
 */

import type { FilterValue } from 'tdesign-vue-next';
import type { Ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRequest } from 'vue-request';

import DbResourceModel from '@services/model/db-resource/DbResource';
import { listTag } from '@services/source/tag';

import { useGlobalBizs } from '@stores';

import {
  getCloudRegionNameDisplay,
  getCloudZoneName,
  readResourceDbTypes,
  specialOptionLabelMap,
  SpecialOptions,
} from '@common/const';

import MultipleInput from '@components/db-table/components/MultipleInput.vue';
import MultipleSelect from '@components/db-table/components/MultipleSelect.vue';
import SingleSelect from '@components/db-table/components/SingleSelect.vue';

import { ResourcePool } from '../../../type';
import RangeFilter from '../components/RangeFilter.vue';
import ResourceOwnerFilter from '../components/ResourceOwnerFilter.vue';
import fieldLabels from '../components/search-box/components/field-labels';
import type SearchBox from '../components/search-box/Index.vue';
import { normalizeSearch, type SearchParams } from '../components/search-box/search';

type Option = { label: string; value: string };
type HeaderContext = ReturnType<InstanceType<typeof SearchBox>['getHeaderContext']>;

const columnFields = {
  agent_status: 'agent_status',
  bk_cloud_name: 'bk_cloud_ids',
  bk_cloud_region: 'bk_cloud_region',
  bk_cloud_zone: 'bk_cloud_zone',
  bk_cpu: 'cpu',
  bkMemText: 'mem',
  device_class: 'device_class',
  ip: 'hosts',
  os_name: 'os_names',
  status: 'status',
  sub_zone: 'subzone_ids',
  total_data_storage_cap: 'disk',
} as const;

export const useColumnFilter = (params: {
  getContext: () => HeaderContext | undefined;
  search: (value: SearchParams) => Promise<boolean>;
  searchParams: Ref<SearchParams>;
  type: ResourcePool;
}) => {
  const { t } = useI18n();
  const globalBizs = useGlobalBizs();
  const { data: tags } = useRequest(listTag, {
    defaultParams: [{ limit: -1, offset: 0, type: 'resource' }],
  });
  const ownerFields =
    params.type === ResourcePool.global
      ? ['for_biz', 'resource_type', 'label_names']
      : ['resource_type', 'label_names'];
  const context = computed(params.getContext);
  const inventory = computed(() => context.value?.inventory ?? []);
  const optionList = computed<Record<string, Option[]>>(() => {
    const options: Record<string, Option[]> = {
      agent_status: [
        { label: t('正常'), value: '1' },
        { label: t('异常'), value: '0' },
      ],
      bk_cloud_ids: inventory.value.map((host) => ({
        label: `${host.bk_cloud_name || host.bk_cloud_id}[${host.bk_cloud_id}]`,
        value: String(host.bk_cloud_id),
      })),
      bk_cloud_region: (context.value?.regions ?? []).map((item) => ({
        label: getCloudRegionNameDisplay(item.bk_cloud_region),
        value: item.bk_cloud_region,
      })),
      bk_cloud_zone: (context.value?.cloudZones ?? [])
        .filter(
          (item) =>
            !params.searchParams.value.bk_cloud_region ||
            item.bk_cloud_region === params.searchParams.value.bk_cloud_region,
        )
        .map((item) => ({ label: getCloudZoneName(item.bk_cloud_zone), value: item.bk_cloud_zone })),
      device_class: inventory.value.map((host) => ({
        label: host.device_class || specialOptionLabelMap[SpecialOptions.EMPTY],
        value: host.device_class || SpecialOptions.EMPTY,
      })),
      for_biz: globalBizs.bizListWithPublic
        .filter((biz) => biz.status === 'managed')
        .map((biz) => ({
          label: `${biz.name} (#${biz.bk_biz_id}${biz.english_name ? `, ${biz.english_name}` : ''})`,
          value: String(biz.bk_biz_id),
        })),
      label_names: (tags.value?.results ?? []).map((tag) => ({ label: tag.value, value: tag.value })),
      os_names: inventory.value.map((host) => ({
        label: host.os_name || specialOptionLabelMap[SpecialOptions.EMPTY],
        value: host.os_name || SpecialOptions.EMPTY,
      })),
      resource_type: [
        ...readResourceDbTypes,
        {
          label: specialOptionLabelMap[SpecialOptions.PUBLIC],
          value: SpecialOptions.PUBLIC,
        },
      ],
      status: Object.entries(DbResourceModel.ResourceStatusDisplayMap).map(([value, label]) => ({ label, value })),
      subzone_ids: (context.value?.subzones ?? [])
        .filter(
          (item) =>
            (!params.searchParams.value.bk_cloud_region ||
              item.bk_cloud_region === params.searchParams.value.bk_cloud_region) &&
            (!params.searchParams.value.bk_cloud_zone ||
              item.bk_cloud_zone === params.searchParams.value.bk_cloud_zone),
        )
        .map((item) => ({ label: item.bk_sub_zone, value: String(item.bk_sub_zone_id) })),
    };
    return Object.fromEntries(
      Object.entries(options).map(([field, items]) => {
        const result = new Map(items.map((item) => [item.value, item]));
        if (field === 'subzone_ids') {
          result.set(SpecialOptions.EMPTY, {
            label: specialOptionLabelMap[SpecialOptions.EMPTY],
            value: SpecialOptions.EMPTY,
          });
        }
        // 已选值可能来自旧收藏或下钻，不能因候选变化丢失回显。
        (params.searchParams.value[field]?.split(',') ?? []).forEach((value) => {
          if (!result.has(value)) {
            result.set(value, { label: value, value });
          }
        });
        return [field, [...result.values()]];
      }),
    );
  });

  const tableFilterValue = computed(() => ({
    ...Object.fromEntries(
      Object.entries(columnFields).map(([key, field]) => [key, params.searchParams.value[field] ?? '']),
    ),
    resourceOwner: ownerFields
      .flatMap((field) => (params.searchParams.value[field]?.split(',') ?? []).map((value) => `${field}#${value}`))
      .join(','),
  }));
  const columnFilter = computed(() => ({
    ...Object.fromEntries(
      Object.entries(columnFields).map(([key, field]) => {
        const baseFilter = { showConfirmAndReset: true };
        if (field === 'hosts') {
          return [
            key,
            {
              ...baseFilter,
              component: markRaw(MultipleInput),
              props: { placeholder: t('请输入 IP，支持批量粘贴') },
            },
          ];
        }
        if (['cpu', 'disk', 'mem'].includes(field)) {
          return [
            key,
            {
              ...baseFilter,
              component: markRaw(RangeFilter),
              props: { disabled: Boolean(params.searchParams.value.spec_id) },
            },
          ];
        }
        return [
          key,
          {
            ...baseFilter,
            component: markRaw(
              ['agent_status', 'bk_cloud_region', 'bk_cloud_zone', 'device_class', 'os_names'].includes(field)
                ? SingleSelect
                : MultipleSelect,
            ),
            props: { list: optionList.value[field] },
          },
        ];
      }),
    ),
    resourceOwner: {
      component: markRaw(ResourceOwnerFilter),
      props: {
        list: ownerFields.map((field) => ({
          children: optionList.value[field].map((item) => ({ ...item, value: `${field}#${item.value}` })),
          label: fieldLabels[field],
          value: field,
        })),
      },
      showConfirmAndReset: true,
    },
  }));

  const handleFilterChange = (value: FilterValue) => {
    const nextParams = { ...params.searchParams.value };
    Object.entries(columnFields).forEach(([key, field]) => {
      const item = value[key] ?? '';
      const text = Array.isArray(item) ? item.join(',') : String(item);
      if (text) {
        nextParams[field] = text;
      } else {
        delete nextParams[field];
      }
    });
    const ownerValue = value.resourceOwner ?? '';
    const encoded = Array.isArray(ownerValue) ? ownerValue.join(',') : String(ownerValue);
    ownerFields.forEach((field) => {
      const values = encoded
        .split(',')
        .filter((item) => item.startsWith(`${field}#`))
        .map((item) => item.slice(field.length + 1));
      const selected = field === 'label_names' ? values.join(',') : values[0];
      if (selected) {
        nextParams[field] = selected;
      } else {
        delete nextParams[field];
      }
    });
    if (nextParams.bk_cloud_region !== params.searchParams.value.bk_cloud_region) {
      delete nextParams.bk_cloud_zone;
      delete nextParams.subzone_ids;
    }
    if (nextParams.bk_cloud_zone !== params.searchParams.value.bk_cloud_zone) {
      delete nextParams.subzone_ids;
    }
    if (nextParams.resource_type !== params.searchParams.value.resource_type) {
      delete nextParams.spec_id;
      delete nextParams.spec_machine_type;
    }
    return params.search(normalizeSearch(nextParams));
  };

  return { columnFilter, handleFilterChange, tableFilterValue };
};
