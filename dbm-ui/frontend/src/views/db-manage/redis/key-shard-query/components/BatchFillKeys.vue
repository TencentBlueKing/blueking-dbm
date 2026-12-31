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
  <BkButton
    class="key-shard-query-fill-keys"
    text
    theme="primary"
    @click="isShow = true">
    <DbIcon
      v-bk-tooltips="t('多个Key用逗号、换行或空格分隔\n仅支持精确匹配，*等通配符按普通字符处理')"
      type="bulk-edit" />
  </BkButton>
  <DbDialog
    :is-show="isShow"
    :quick-close="false"
    :title="t('批量填充 Key')"
    :width="640"
    @closed="handleClose">
    <div class="key-shard-query-fill-keys-content">
      <div class="mb-12">{{ t('一行一个 Key，写入当前所有已填集群的行') }}</div>
      <DbInput
        v-model="keysText"
        :placeholder="t('user:rank:10086\nsession:token:abc')"
        :rows="8"
        type="textarea" />
    </div>
    <template #footer>
      <BkButton
        class="mr-8 w-88"
        theme="primary"
        @click="handleConfirm">
        {{ t('写入全部行') }}
      </BkButton>
      <BkButton
        class="w-88"
        @click="handleClose">
        {{ t('取消') }}
      </BkButton>
    </template>
  </DbDialog>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import { useEventBus, useMarkChanged } from '@hooks';

  type Emits = (e: 'change', keys: string[]) => void;

  const emits = defineEmits<Emits>();
  const { t } = useI18n();
  const markChanged = useMarkChanged();
  const eventBus = useEventBus();

  const isShow = ref(false);
  const keysText = ref('');

  const handleClose = () => {
    isShow.value = false;
  };

  const handleConfirm = () => {
    const keys = keysText.value.split(/\r?\n/).filter((key) => key.length > 0);
    if (keys.length === 0) {
      handleClose();
      return;
    }
    emits('change', keys);
    markChanged();
    eventBus.emit('editable-table-validate');
    keysText.value = '';
    handleClose();
  };
</script>

<style lang="less" scoped>
  .key-shard-query-fill-keys-content {
    font-size: 12px;
    color: #63656e;
  }
</style>
