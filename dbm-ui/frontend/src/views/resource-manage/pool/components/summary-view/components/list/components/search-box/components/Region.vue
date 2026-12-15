<template>
  <BkComposeFormItem class="search-box-select-region">
    <DbSelect
      v-model="cityCode"
      clearable
      style="width: 100px"
      @change="handleChangeCity">
      <DbOption
        v-for="item in citiyList"
        :key="item.city_code"
        :label="item.city_name"
        :value="item.city_code" />
    </DbSelect>
    <DbSelect
      v-model="subzoneIds"
      collapse-tags
      :disabled="!cityCode"
      filterable
      multiple
      multiple-mode="tag"
      show-select-all
      @change="handleChangeSubzone">
      <DbOption
        v-for="item in renderSubzoneList"
        :key="item.value"
        :label="item.label"
        :value="item.value" />
    </DbSelect>
  </BkComposeFormItem>
</template>

<script setup lang="ts">
  import { useRequest } from 'vue-request';

  import { getCommonCities, getInfrasSubzonesByCity, listLogicCities } from '@services/source/infras';

  import { specialOptionLabelMap, SpecialOptions } from '@common/const';

  type CityItem = ServiceReturnType<typeof getCommonCities>['common'][number];

  interface Props {
    model: Record<string, string>;
  }

  type Emits = (
    e: 'change',
    value: {
      city: string;
      subzone_ids: string;
    },
  ) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const citiyList = ref<CityItem[]>([]);
  const cityCode = ref('');
  const subzoneIds = ref<string[]>([]);

  const renderSubzoneList = computed(() => {
    const emptyItem = {
      label: specialOptionLabelMap[SpecialOptions.EMPTY],
      value: SpecialOptions.EMPTY,
    };

    if (cityCode.value === SpecialOptions.EMPTY) {
      return [emptyItem];
    }

    // 城市下拉的 city_code 是逻辑城市名，园区的 bk_city_code 是 IDC 城市名，两者多对一，不能直接比；
    // 先用园区的 bk_city（IDC 城市 ID）换算成所属逻辑城市再比较，换算不到时退回原来的名称比较
    return (subzoneList.value || [])
      .filter((item) => (logicalCityNameMap.value[item.bk_city] ?? item.bk_city_code) === cityCode.value)
      .map((item) => ({
        label: item.bk_sub_zone,
        value: `${item.bk_sub_zone_id}`,
      }))
      .concat(emptyItem);
  });

  useRequest(getCommonCities, {
    onSuccess(data) {
      citiyList.value = data.common
        .concat(data.internal)
        .filter((item) => item.city_code !== 'default')
        .concat({
          city_code: SpecialOptions.EMPTY,
          city_name: specialOptionLabelMap[SpecialOptions.EMPTY],
          inventory: 0,
          inventory_tag: '',
        });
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
      if (props.model.city) {
        cityCode.value = props.model.city;
      }
      if (props.model.subzone_ids) {
        subzoneIds.value = props.model.subzone_ids.split(',');
      }
    },
    {
      immediate: true,
    },
  );

  const getLocalValue = () => ({
    city: cityCode.value,
    subzone_ids: subzoneIds.value.join(','),
  });

  const handleChangeCity = () => {
    subzoneIds.value = [];
    emits('change', getLocalValue());
  };

  const handleChangeSubzone = () => {
    emits('change', getLocalValue());
  };
</script>

<style lang="less" scoped>
  .search-box-select-region {
    display: flex;
    width: 100%;

    :deep(.bk-compose-form-item-tail) {
      flex: 1;
    }
  }
</style>
