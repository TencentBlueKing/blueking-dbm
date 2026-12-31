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
  <BkFormItem
    class="apply-zones-item"
    :description="t('可用区下任意园区均可命中；同一可用区的不同园区不算分散')"
    :label="t('可用区')"
    property="details.bk_cloud_zone_list"
    required
    :rules="formRules">
    <BkLoading :loading="loading">
      <div class="apply-zones-cards">
        <!-- 跨可用区：默认随机，可自选至少 2 个；无容灾：默认随机，可单选 1 个；固定随机：仅随机 -->
        <ZoneCard
          v-if="isCrossSubzone || isNoneAffinity || isFixedRandom"
          :selected="isRandomSelected"
          :subzones="isFixedRandom ? [] : [t('所选地域内任选 {n} 个可用区', { n: isCrossSubzone ? 2 : 1 })]"
          :title="t('随机')"
          @select="handleSelectRandom" />
        <template v-if="!isFixedRandom">
          <ZoneCard
            v-for="zoneItem in zoneList"
            :key="zoneItem.bk_cloud_zone"
            :selected="modelValue.bk_cloud_zone_list.includes(zoneItem.bk_cloud_zone)"
            :subzones="zoneItem.sub_zones"
            :title="getCloudZoneName(zoneItem.bk_cloud_zone)"
            @select="handleSelectZone(zoneItem.bk_cloud_zone)" />
        </template>
      </div>
    </BkLoading>
  </BkFormItem>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getInfrasCloudZones } from '@services/source/infras';

  import { Affinity, getCloudZoneName } from '@common/const';

  import ZoneCard from './components/ZoneCard.vue';

  type CloudZoneItem = ServiceReturnType<typeof getInfrasCloudZones>[number];

  interface Props {
    /** 当前地域标识（作为 region 传给可用区查询接口）；随机为 default */
    disasterToleranceLevel: string;
    region: string;
  }

  interface Expose {
    /** 历史单据的值可能是园区数字 id，无名称映射，降级为随机 */
    setInitZoneList(zoneNames: Array<number | string>): void;
  }

  const props = defineProps<Props>();

  const modelValue = defineModel<{
    /** 可用区（接口无独立 id，提交体 bk_cloud_zone_list 存可用区名称；历史单据为园区数字 id） */
    bk_cloud_zone_list: Array<number | string>;
  }>({
    required: true,
  });

  const { t } = useI18n();

  const zoneList = shallowRef<CloudZoneItem[]>([]);

  const { loading, run } = useRequest(getInfrasCloudZones, {
    manual: true,
    onSuccess: (data) => {
      zoneList.value = data;
    },
  });

  const isCrossSubzone = computed(() => props.disasterToleranceLevel === Affinity.CROS_SUBZONE);
  const isNoneAffinity = computed(() => props.disasterToleranceLevel === Affinity.NONE);
  // MongoDB 跨可用区（强/弱）与线上一致：只支持随机，不支持指定可用区
  const isMongoFixedRandom = computed(() =>
    [Affinity.CROSS_SUBZONE_STRONG, Affinity.CROSS_SUBZONE_WEAK].includes(props.disasterToleranceLevel as Affinity),
  );
  // MongoDB 跨可用区强/弱、无容灾 + 随机地域：只显示固定随机卡，不拉可用区
  const isFixedRandom = computed(
    () => isMongoFixedRandom.value || (isNoneAffinity.value && (!props.region || props.region === 'default')),
  );
  /** 未选具体可用区时视为随机 */
  const isRandomSelected = computed(() => modelValue.value.bk_cloud_zone_list.length === 0);

  const formRules = [
    {
      required: true,
      trigger: 'change',
      validator: () => {
        // 固定随机 / 未选具体可用区时视为随机，不校验（可用区是否足够由后端调度兜底）
        if (isFixedRandom.value || isRandomSelected.value) {
          return true;
        }
        if (isCrossSubzone.value) {
          return modelValue.value.bk_cloud_zone_list.length >= 2 ? true : t('至少选择n个区', { n: 2 });
        }
        // 无容灾：随机或单选 1 个（单选由 handleSelectZone 保证）
        if (isNoneAffinity.value) {
          return modelValue.value.bk_cloud_zone_list.length <= 1;
        }
        // 指定可用区：必选 1 个
        return modelValue.value.bk_cloud_zone_list.length === 1 ? true : t('园区不能为空');
      },
    },
  ];

  watch(
    () => [props.disasterToleranceLevel, props.region],
    () => {
      // 切换级别或地域：清空已选可用区并重置为随机
      modelValue.value.bk_cloud_zone_list = [];
    },
  );

  watch(
    () => [props.region, props.disasterToleranceLevel],
    () => {
      if (isFixedRandom.value) {
        zoneList.value = [];
        modelValue.value.bk_cloud_zone_list = [];
        return;
      }
      if (props.region && props.region !== 'default') {
        // 清空上一地域的卡片数据，避免新请求返回前闪现旧数据
        zoneList.value = [];
        run({ region: props.region });
      }
    },
    { immediate: true },
  );

  /** 选择随机：清空具体可用区 */
  const handleSelectRandom = () => {
    modelValue.value.bk_cloud_zone_list = [];
  };

  /** 选择具体可用区：跨可用区为多选，指定可用区为单选 */
  const handleSelectZone = (zoneName: string) => {
    if (isCrossSubzone.value) {
      const zoneIndex = modelValue.value.bk_cloud_zone_list.indexOf(zoneName);
      if (zoneIndex >= 0) {
        modelValue.value.bk_cloud_zone_list.splice(zoneIndex, 1);
      } else {
        modelValue.value.bk_cloud_zone_list.push(zoneName);
      }
    } else {
      modelValue.value.bk_cloud_zone_list = [zoneName];
    }
  };

  defineExpose<Expose>({
    setInitZoneList(zoneNames: Array<number | string>) {
      if (isFixedRandom.value) {
        modelValue.value.bk_cloud_zone_list = [];
        return;
      }
      const validNames = zoneNames.filter((zoneName): zoneName is string => typeof zoneName === 'string');
      modelValue.value.bk_cloud_zone_list = isNoneAffinity.value ? validNames.slice(0, 1) : validNames;
    },
  });
</script>

<style lang="less" scoped>
  .apply-zones-label {
    cursor: pointer;
    border-bottom: 1px dashed #979ba5;
  }

  .apply-zones-cards {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
</style>
