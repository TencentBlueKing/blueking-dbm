<template>
  <AuthTemplate
    action-id="spec_manage"
    class="mr-8"
    :resource="dbType">
    <DbPopconfirm
      :confirm-handler="() => handleBatchUpdate()"
      :hide-on-click="false"
      placement="top"
      :title="t('批量修改应用范围')"
      :width="430">
      <BkButton
        class="opration-button"
        :disabled="disabled"
        text>
        {{ t('修改应用范围') }}
      </BkButton>
      <template #content>
        <BkRadioGroup
          v-model="bizScope"
          class="batch-edit-biz-scope mt-4">
          <BkRadio
            v-for="item in BizScopesInfoList"
            :key="item.id"
            class="biz-scope-item"
            :label="item.id">
            <DbIcon
              svg
              :type="item.icon" />
            <span class="ml-4">{{ item.label }}</span>
          </BkRadio>
        </BkRadioGroup>
        <BizSelector
          v-if="bizScope === BizScopes.BIZS"
          v-model="selectBizList"
          class="mt-12"
          :popover-options="{
            zIndex: 1000000,
          }" />
      </template>
    </DbPopconfirm>
  </AuthTemplate>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import type ResourceSpecModel from '@services/model/resource-spec/resourceSpec';
  import { batchCommonUpdate } from '@services/source/dbresourceSpec';

  import type { DBTypes } from '@common/const';

  import { messageSuccess, messageWarn } from '@utils';

  import { BizScopes, BizScopesInfoList } from '../consts/bizScope';

  import BizSelector from './common/BizSelector.vue';

  interface Props {
    dataList: ResourceSpecModel[];
    dbType: DBTypes;
  }

  type Emits = (e: 'success') => void;

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const bizScope = ref(BizScopes.ALL);
  const selectBizList = ref<number[]>([]);

  const disabled = computed(() => props.dataList.length === 0);

  const { runAsync: runBatchCommonUpdate } = useRequest(batchCommonUpdate, {
    manual: true,
    onSuccess: () => {
      messageSuccess(t('操作成功'));
      emits('success');
    },
  });

  const handleBatchUpdate = () => {
    // 选「指定业务」但没选业务时 biz_scope 为 []，后端会按「全部业务」落库，等于静默扩大应用范围，这里拦下
    // reject 让 DbPopconfirm 保持打开，用户补选后可直接再点确定
    if (bizScope.value === BizScopes.BIZS && selectBizList.value.length === 0) {
      messageWarn(t('指定业务不能为空'));
      return Promise.reject();
    }
    return runBatchCommonUpdate({
      biz_scope: bizScope.value === BizScopes.ALL ? [] : selectBizList.value,
      spec_ids: props.dataList.map((item) => item.spec_id),
    });
  };
</script>

<style lang="less">
  .batch-edit-biz-scope {
    display: flex;
    flex-direction: column;

    .bk-radio {
      width: fit-content;
      margin-left: 0;
    }

    .biz-scope-item {
      &:not(:first-child) {
        margin-top: 8px;
      }

      .bk-radio-label {
        display: flex;
        align-items: center;
        margin-left: 8px;
      }

      .db-svg-icon {
        font-size: 20px;
      }
    }
  }
</style>
