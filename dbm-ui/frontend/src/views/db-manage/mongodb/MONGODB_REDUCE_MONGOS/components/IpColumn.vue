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
  <!-- 必须带 field + required：无 field 的列整表校验直接跳过，空选也能提交出一张空操作单据 -->
  <EditableColumn
    :disabled-method="() => (!cluster.id ? t('请先输入合法的集群域名') : false)"
    field="hosts"
    :label="t('缩容的IP')"
    :min-width="200"
    required>
    <EditableSelect
      v-model="localValue"
      filterable
      :list="ipSelectList"
      multiple
      @change="handleChange">
      <template #option="{ item }">
        <div
          v-bk-tooltips="{
            disabled: !item.disabled,
            content: item.tip,
            placement: 'top',
          }"
          class="option-item">
          <DbStatus :theme="item.status === 'running' ? 'success' : 'danger'" />
          <span class="text-overflow">{{ item.label }}</span>
          <span>{{ item.bk_city ? `(${item.bk_city})` : '' }}</span>
        </div>
      </template>
    </EditableSelect>
  </EditableColumn>
</template>
<script lang="ts" setup>
  import _ from 'lodash';
  import type { UnwrapRef } from 'vue';
  import { useI18n } from 'vue-i18n';

  import MongoDBModel from '@services/model/mongodb/mongodb';

  interface Props {
    cluster: {
      id: number;
      mongos: MongoDBModel['mongos'];
      spec_config: MongoDBModel['mongos'][0]['spec_config'];
    };
  }

  const props = defineProps<Props>();

  const modelValue = defineModel<
    {
      bk_cloud_id: number;
      bk_host_id: number;
      ip: string;
    }[]
  >({
    default: () => [],
    required: true,
  });
  const { t } = useI18n();
  const localValue = ref<string[]>([]);

  const ipSelectList = computed(() => {
    const currentSpec = {
      ...props.cluster.spec_config,
      count: props.cluster.mongos.length || 0,
    };
    const reduceIpList = props.cluster.mongos.map((item) => ({
      disabled: false,
      label: item.ip,
      value: item.ip,
      ...item,
    }));
    if (currentSpec.count - localValue.value.length < 3) {
      return reduceIpList.map((item) => {
        Object.assign(item, {
          disabled: !localValue.value.includes(item.value as string),
          tip: t('缩容后不能少于2台'),
        });
        return item;
      });
    }
    return reduceIpList.map((item) => {
      Object.assign(item, {
        disabled: false,
      });
      return item;
    });
  });

  watch(ipSelectList, () => {
    if (ipSelectList.value.length > 0 && modelValue.value.length > 0) {
      const ipMap = ipSelectList.value.reduce(
        (prev, item) => {
          if (!item.disabled) {
            return Object.assign(prev, { [item.ip]: item });
          }
          return prev;
        },
        {} as Record<string, Props['cluster']['mongos'][number]>,
      );
      modelValue.value = modelValue.value.reduce<UnwrapRef<typeof modelValue>>((prev, item) => {
        if (ipMap[item.ip]) {
          return prev.concat({
            bk_cloud_id: item.bk_cloud_id,
            bk_host_id: item.bk_host_id,
            ip: item.ip,
          });
        }
        return prev;
      }, []);
    }
  });

  const handleChange = (value: string[]) => {
    modelValue.value = ipSelectList.value
      .filter((item) => value.includes(item.ip))
      .map((item) => ({
        bk_cloud_id: item.bk_cloud_id,
        bk_host_id: item.bk_host_id,
        ip: item.ip,
      }));
  };

  watch(
    modelValue,
    (newValue, oldValue) => {
      if (_.isEqual(newValue, oldValue)) {
        return;
      }
      localValue.value = modelValue.value.map((item) => item.ip);
    },
    {
      immediate: true,
    },
  );
</script>
<style lang="less" scoped>
  .option-item {
    display: flex;
    width: 100%;
    align-items: center;
  }
</style>
