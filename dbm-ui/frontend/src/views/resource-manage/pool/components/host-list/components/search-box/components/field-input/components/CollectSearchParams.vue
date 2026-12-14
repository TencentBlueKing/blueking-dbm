<template>
  <div class="resource-pool-search-favorites">
    <DbSelect
      v-model="collectName"
      filterable
      :placeholder="t('请选择收藏的条件')"
      @change="handleCollectChange">
      <DbOption
        v-for="(item, index) in list"
        :key="`${item.name}_${index}`"
        :label="item.name"
        :value="item.name">
        <div class="resource-pool-search-favorite-option">
          <span>{{ item.name }}</span>
          <BkPopConfirm
            :content="t('删除后将不可恢复，请谨慎操作！')"
            :title="t('确认删除该收藏？')"
            trigger="click"
            @confirm="handleRemove(item)">
            <DbIcon
              type="close"
              @click.stop />
          </BkPopConfirm>
        </div>
      </DbOption>
    </DbSelect>
    <BkPopover
      class="resource-pool-search-favorite-trigger"
      :is-show="isShowForm"
      theme="light"
      trigger="manual"
      :width="280">
      <BkButton
        :disabled="isDisabled || isSubmitting"
        @click="handleShowForm"
        >{{ t('收藏条件') }}</BkButton
      >
      <template #content>
        <div class="resource-pool-search-favorite-form">
          <div class="resource-pool-search-favorite-title">{{ t('设置为收藏条件') }}</div>
          <DbForm
            ref="formRef"
            form-type="vertical"
            :model="formData"
            :rules="rules">
            <DbFormItem
              :label="t('条件名称')"
              property="name"
              required>
              <DbInput
                v-model.trim="formData.name"
                @enter="handleSubmit" />
            </DbFormItem>
          </DbForm>
          <div class="resource-pool-search-favorite-actions">
            <BkButton
              :loading="isSubmitting"
              size="small"
              theme="primary"
              @click="handleSubmit"
              >{{ t('确定') }}</BkButton
            >
            <BkButton
              :disabled="isSubmitting"
              size="small"
              @click="closePopover"
              >{{ t('取消') }}</BkButton
            >
          </div>
        </div>
      </template>
    </BkPopover>
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getProfile, upsertProfile } from '@services/source/profile';

  import { normalizeSearch, type SearchParams } from '../../../search';

  interface Props {
    enableSpec: boolean;
    searchParams: SearchParams;
  }

  type Emits = (e: 'change', value: SearchParams, enableSpec: boolean) => void;
  interface Favorite {
    enableSpec?: boolean;
    name: string;
    params: Record<string, unknown>;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();
  const { t } = useI18n();
  const PRIMARY_KEY = 'resource_pool_search_params';
  const formRef = useTemplateRef('formRef');
  const isShowForm = ref(false);
  const isSubmitting = ref(false);
  const collectName = ref('');
  const list = shallowRef<Favorite[]>([]);
  const formData = reactive({ name: '' });
  const isDisabled = computed(() => Object.keys(normalizeSearch(props.searchParams)).length === 0);
  let changeBySelect = false;

  watch([() => props.searchParams, () => props.enableSpec], () => {
    if (changeBySelect) {
      changeBySelect = false;
    } else {
      collectName.value = '';
    }
  });

  const rules = {
    name: [
      {
        message: t('条件名称已存在'),
        trigger: 'blur',
        validator: (value: string) => list.value.every((item) => item.name !== value),
      },
    ],
  };

  useRequest(getProfile, {
    onSuccess(data) {
      const values: unknown = data.profile.find((item) => item.label === PRIMARY_KEY)?.values;
      if (Array.isArray(values)) {
        list.value = values.filter(
          (value): value is Favorite =>
            !!value &&
            typeof value === 'object' &&
            typeof value.name === 'string' &&
            !!value.params &&
            typeof value.params === 'object',
        );
      }
    },
  });

  const closePopover = () => {
    if (isSubmitting.value) {
      return false;
    }
    const wasOpen = isShowForm.value;
    isShowForm.value = false;
    return wasOpen;
  };

  const handleShowForm = () => {
    formData.name = '';
    isShowForm.value = true;
  };

  const handleSubmit = async () => {
    if (isSubmitting.value) {
      return;
    }
    isSubmitting.value = true;
    try {
      await formRef.value!.validate();
      const profileValue = [
        ...list.value,
        {
          enableSpec: props.enableSpec,
          name: formData.name,
          params: { ...props.searchParams },
        },
      ];
      await upsertProfile({ label: PRIMARY_KEY, values: profileValue });
      list.value = profileValue;
      collectName.value = formData.name;
      isShowForm.value = false;
    } catch {
      // 校验信息留在表单，请求错误由请求层展示。
    } finally {
      isSubmitting.value = false;
    }
  };

  const handleCollectChange = (value: string) => {
    const result = list.value.find((item) => item.name === value);
    if (result) {
      closePopover();
      changeBySelect = true;
      emits('change', normalizeSearch(result.params), result.enableSpec ?? true);
    }
  };

  const handleRemove = async (payload: Favorite) => {
    const result = list.value.filter((item) => item !== payload);
    await upsertProfile({ label: PRIMARY_KEY, values: result });
    list.value = result;
    if (collectName.value === payload.name) {
      collectName.value = '';
    }
  };

  defineExpose({
    closePopover,
    isPopoverOpen: () => isShowForm.value,
  });
</script>
<style lang="less">
  .resource-pool-search-favorites {
    display: flex;
    align-items: center;
    gap: 8px;

    .resource-pool-search-favorite-trigger {
      flex: none;
      margin-left: auto;
    }

    > .dbm-select {
      flex: 1;
      min-width: 0;
    }
  }

  .resource-pool-search-favorite-form {
    padding: 16px;
  }

  .resource-pool-search-favorite-title {
    margin-bottom: 16px;
    font-size: 14px;
    color: #313238;
  }

  .resource-pool-search-favorite-actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 16px;
  }

  .resource-pool-search-favorite-option {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
</style>
