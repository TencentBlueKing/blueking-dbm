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
    class="apply-item-disaster-tolerance-level-mongodb"
    :label="t('容灾级别')"
    property="details.disaster_tolerance_level"
    required>
    <BkRadioGroup
      v-model="modelValue"
      :disabled="isAdjustApply">
      <BkRadio
        v-for="item in radioDataList"
        :key="item.value"
        :label="item.value">
        <span
          v-bk-tooltips="item.description"
          class="disaster-tolerance-level-description">
          {{ item.label }}
        </span>
      </BkRadio>
    </BkRadioGroup>
  </BkFormItem>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import { useTicketModifyState } from '@hooks';

  import { useSystemEnviron } from '@stores';

  import { Affinity, mongodbAffinityMap } from '@common/const';

  const modelValue = defineModel<string>({
    required: true,
  });

  const { AFFINITY: systemAffinityList } = useSystemEnviron().urls;

  // 调整申请只能改规格与资源标签，容灾级别、地域、园区只读
  const isAdjustApply = Boolean(useTicketModifyState()?.isAdjustApply);

  const { t } = useI18n();

  const descriptionMap: Record<string, string> = {
    [Affinity.CROSS_RACK]: t('不限制主机所在可用区，但mongos、同一副本集主机必须分布在不同机架'),
    [Affinity.CROSS_SUBZONE_STRONG]: t('mongos、同一副本集主机必须分布在不同可用区'),
    [Affinity.CROSS_SUBZONE_WEAK]: t('mongos、同一副本集主机至少跨 2 个可用区，且同一可用区时必须分布在不同机架'),
    [Affinity.NONE]: t('主机分布无任何约束'),
    [Affinity.SAME_SUBZONE_CROSS_SWTICH]: t('主机必须部署在指定可用区内，且mongos、同一副本集主机必须分布在不同机架'),
  };

  const getAffinityItem = (key: string) => ({
    description: descriptionMap[key],
    label: mongodbAffinityMap[key as Affinity],
    value: key,
  });

  let radioDataList: ReturnType<typeof getAffinityItem>[] = [];

  const defaultAffinityList = [
    Affinity.CROSS_SUBZONE_STRONG,
    Affinity.CROSS_SUBZONE_WEAK,
    Affinity.SAME_SUBZONE_CROSS_SWTICH,
    Affinity.CROSS_RACK,
  ];
  const radioAffinityList = systemAffinityList.some((systemAffinityItem) => systemAffinityItem.value === Affinity.NONE)
    ? [...defaultAffinityList, Affinity.NONE]
    : defaultAffinityList;
  radioDataList = radioAffinityList.map((key) => getAffinityItem(key));
</script>

<style lang="less">
  .apply-item-disaster-tolerance-level-mongodb {
    .disaster-tolerance-level-description {
      cursor: pointer;
      border-bottom: 1px dashed #979ba5;
    }
  }
</style>
