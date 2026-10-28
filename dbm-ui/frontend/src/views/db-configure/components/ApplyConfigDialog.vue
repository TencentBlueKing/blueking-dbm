<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
-->

<template>
  <!-- 未获取到运行值：普通二次确认，不展示预览表；否则展示不一致参数预览表 -->
  <BkDialog
    v-if="isRuntimeNotFetched"
    v-model:is-show="isShow"
    :width="680">
    <template #header>
      <span>{{ t('确认应用设定值') }}</span>
    </template>
    <p class="param-apply-desc">
      {{ t('当前参数页未获取到参数运行值，将直接应用该页全部参数的设定值。') }}
    </p>
    <template #footer>
      <BkButton
        class="mr-8 param-apply-footer-button"
        :loading="submitting"
        theme="primary"
        @click="handleApply">
        {{ t('应用') }}
      </BkButton>
      <BkButton
        class="param-apply-footer-button"
        @click="isShow = false">
        {{ t('取消') }}
      </BkButton>
    </template>
  </BkDialog>
  <BkDialog
    v-else
    v-model:is-show="isShow"
    :width="680">
    <template #header>
      <span>{{ t('确认应用设定值') }}</span>
    </template>
    <p class="param-apply-desc mb-16">
      {{ t('本次将应用当前参数页全部参数的设定值（共n个）。', { n: items.length }) }}
    </p>
    <div class="param-apply-preview-title mb-8">
      {{ t('运行值不一致的参数（n）', { n: inconsistentItems.length }) }}
    </div>
    <PrimaryTable
      :data="inconsistentItems"
      :max-height="200"
      row-key="conf_name">
      <TableColumn
        col-key="conf_name"
        ellipsis
        :min-width="200"
        :title="t('参数名')" />
      <TableColumn
        col-key="conf_value"
        :min-width="140"
        :title="t('设定值')">
        <template #default="{ row }: { row: ParameterConfigItem }">
          <TextOverflowLayout class="param-apply-value">
            {{ row.flag_encrypt === 1 ? '******' : (row.conf_value ?? '--') }}
          </TextOverflowLayout>
        </template>
      </TableColumn>
      <TableColumn
        col-key="runtime_value"
        :min-width="220"
        :title="t('运行值')">
        <template #default="{ row }: { row: ParameterConfigItem }">
          <RuntimeValue
            :encrypted="row.flag_encrypt === 1"
            readonly
            :runtime="runtimeConfigMap[row.conf_name]" />
        </template>
      </TableColumn>
    </PrimaryTable>
    <template #footer>
      <BkButton
        class="mr-8 param-apply-footer-button"
        :loading="submitting"
        theme="primary"
        @click="handleApply">
        {{ t('应用') }}
      </BkButton>
      <BkButton
        class="param-apply-footer-button"
        @click="isShow = false">
        {{ t('取消') }}
      </BkButton>
    </template>
  </BkDialog>
</template>

<script setup lang="ts">
  import { Message } from 'bkui-vue';
  import { useI18n } from 'vue-i18n';

  import { type ParameterConfigItem, pushLevelConfig } from '@services/source/configs';

  import { useUserProfile } from '@stores';

  import TextOverflowLayout from '@components/text-overflow-layout/Index.vue';

  import type { RuntimeConfig } from '@views/db-configure/components/runtime-config';
  import RuntimeValue from '@views/db-configure/components/RuntimeValue.vue';

  interface Props {
    bkBizId: number | string;
    clusterId?: number | string;
    confFile: string;
    confType: string;
    items: ParameterConfigItem[];
    runtimeConfigMap: Record<string, RuntimeConfig>;
  }

  type Emits = (e: 'success') => void;

  const props = defineProps<Props>();
  const emit = defineEmits<Emits>();

  const isShow = defineModel<boolean>('isShow', { default: false });

  const { t } = useI18n();
  const router = useRouter();
  const userProfile = useUserProfile();
  const submitting = ref(false);

  const inconsistentItems = computed(() =>
    props.items.filter((item) => props.runtimeConfigMap[item.conf_name]?.comparison === 'inconsistent'),
  );
  // 页面级运行值未获取：后台把该页全部参数置为 unknown，无任何一致/不一致结论。
  const isRuntimeNotFetched = computed(
    () =>
      props.items.length > 0 &&
      props.items.every((item) => (props.runtimeConfigMap[item.conf_name]?.comparison ?? 'unknown') === 'unknown'),
  );

  const handleApply = async () => {
    if (props.clusterId === undefined) {
      return;
    }
    submitting.value = true;
    try {
      const { root_id: rootId } = await pushLevelConfig({
        bk_biz_id: props.bkBizId,
        cluster_id: props.clusterId,
        conf_file: props.confFile,
        conf_type: props.confType,
        created_by: userProfile.username,
      });
      const { href } = router.resolve({
        name: 'taskHistoryDetail',
        params: { root_id: rootId },
      });
      Message({
        delay: 6000,
        dismissable: false,
        message: h('div', { style: 'width: 100%; display: flex; justify-content: space-between;' }, [
          h('span', {}, t('任务提交成功')),
          h('a', { href, target: '_blank' }, t('查看详情')),
        ]),
        theme: 'success',
      });
      isShow.value = false;
      emit('success');
    } finally {
      submitting.value = false;
    }
  };
</script>

<style lang="less" scoped>
  .param-apply-desc {
    font-size: 14px;
    line-height: 22px;
    color: #63656e;
  }

  .param-apply-preview-title {
    font-size: 14px;
    font-weight: 700;
    color: #313238;
  }

  .param-apply-value {
    color: #3a84ff;
  }

  .param-apply-footer-button {
    min-width: 88px;
  }
</style>
