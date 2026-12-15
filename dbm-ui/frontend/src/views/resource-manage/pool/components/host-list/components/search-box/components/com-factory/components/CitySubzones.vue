<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License athttps://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
-->

<template>
  <BkComposeFormItem class="search-city-subzones">
    <DbSelect
      v-model="cityCode"
      clearable
      style="width: 100px"
      @change="handleCityChange">
      <DbOptionGroup group-style="divider">
        <DbOption
          v-for="item in citiyList"
          :key="item.city_code"
          :label="item.city_name"
          :value="item.city_code" />
      </DbOptionGroup>
      <DbOptionGroup group-style="divider">
        <DbOption
          :label="specialOptionLabelMap[SpecialOptions.EMPTY]"
          :value="SpecialOptions.EMPTY" />
      </DbOptionGroup>
    </DbSelect>
    <DbSelect
      v-model="subzoneIds"
      collapse-tags
      :disabled="!cityCode"
      filterable
      multiple
      multiple-mode="tag"
      show-select-all
      @change="handleChange">
      <DbOptionGroup
        v-if="filterSubzoneList.length > 0"
        group-style="divider">
        <DbOption
          v-for="item in filterSubzoneList"
          :key="item.value"
          :label="item.label"
          :value="item.value" />
      </DbOptionGroup>
      <DbOptionGroup group-style="divider">
        <DbOption
          :label="specialOptionLabelMap[SpecialOptions.EMPTY]"
          :value="SpecialOptions.EMPTY" />
      </DbOptionGroup>
    </DbSelect>
  </BkComposeFormItem>
</template>
<script setup lang="ts">
  import { useRequest } from 'vue-request';

  import { getCommonCities, getInfrasSubzonesByCity, listLogicCities } from '@services/source/infras';

  import { specialOptionLabelMap, SpecialOptions } from '@common/const';

  type CityItem = ServiceReturnType<typeof getCommonCities>['common'][number];

  interface Props {
    model: Record<string, any>;
  }

  type Emits = (e: 'change', value: any, name?: string) => void;

  defineOptions({
    inheritAttrs: false,
  });

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const cityCode = defineModel<string>({
    default: '',
  });

  const subzoneIds = ref<string[]>([]);
  const citiyList = ref<CityItem[]>([]);

  const filterSubzoneList = computed(() => {
    // 城市下拉的 city_code 是逻辑城市名，园区的 bk_city_code 是 IDC 城市名，两者多对一，不能直接比；
    // 先用园区的 bk_city（IDC 城市 ID）换算成所属逻辑城市再比较，换算不到时退回原来的名称比较
    return (subzoneList.value || [])
      .filter((item) => (logicalCityNameMap.value[item.bk_city] ?? item.bk_city_code) === cityCode.value)
      .map((item) => ({
        label: item.bk_sub_zone,
        value: `${item.bk_sub_zone_id}`,
      }));
  });

  useRequest(getCommonCities, {
    onSuccess(data) {
      citiyList.value = data.common.concat(data.internal).filter((item) => item.city_code !== 'default');
    },
  });

  const { data: subzoneList } = useRequest(getInfrasSubzonesByCity);

  const { data: logicCityList } = useRequest(listLogicCities);

  // IDC 城市 ID → 所属逻辑城市名
  const logicalCityNameMap = computed(() =>
    (logicCityList.value || []).reduce<Record<number, string>>(
      (result, item) => Object.assign(result, { [item.bk_idc_city_id]: item.logical_city_name }),
      {},
    ),
  );

  watch(
    () => props.model,
    () => {
      if (props.model) {
        cityCode.value = props.model.city;
        subzoneIds.value = props.model.subzone_ids;
      }
    },
    {
      immediate: true,
    },
  );

  const handleCityChange = (value: string) => {
    subzoneIds.value = [];
    emits('change', value);
  };

  const handleChange = (value: string[]) => {
    emits('change', value, 'subzone_ids');
  };
</script>
<style lang="less" scoped>
  .search-city-subzones {
    display: flex;
    width: 100%;

    :deep(.bk-compose-form-item-tail) {
      flex: 1;
    }
  }
</style>
