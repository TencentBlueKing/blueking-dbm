<template>
  <Teleport
    v-if="isEditMode"
    to="#dbContentHeaderAppend">
    <span style="font-size: 16px">【{{ formData.config_name }}】</span>
  </Teleport>
  <BkLoading :loading="isDetailLoading">
    <SmartAction :offset-target="getSmartActionOffsetTarget">
      <BkForm
        ref="form"
        class="openarea-template-create mb-32"
        :model="formData">
        <DbCard :title="t('基本信息')">
          <DbFormItem
            :label="t('模块名称')"
            property="config_name"
            required>
            <DbInput
              v-model.trim="formData.config_name"
              :maxlength="32"
              :placeholder="t('请输入模板名称')"
              show-word-limit
              style="width: 560px" />
          </DbFormItem>
        </DbCard>
        <DbCard
          class="mt-18"
          :title="t('模板配置')">
          <!-- property 必须挂在表单项上才参与 formRef.validate()；source_cluster_id 默认 0，内置 required 对数字恒通过，需自定义规则 -->
          <DbFormItem
            :label="t('源集群')"
            property="source_cluster_id"
            required
            :rules="sourceClusterRules">
            <SourceCluster
              ref="sourceClusterRef"
              v-model="formData.source_cluster_id"
              :is-invalid="isSourceDeleted"
              @change="handleChangeCluster" />
          </DbFormItem>
          <!-- 克隆的规则由 configRuleRef.getValue() 内部的表格校验兜住，这里不绑 property -->
          <DbFormItem
            :label="t('克隆的规则')"
            required>
            <ConfigRule
              ref="configRuleRef"
              :cluster-id="formData.source_cluster_id"
              :data="formData.config_rules" />
          </DbFormItem>
          <DbFormItem :label="t('初始化权限规则')">
            <PermissionRule
              ref="permissionRuleRef"
              v-model="permissionRules"
              v-model:source-cluster-id="formData.source_cluster_id" />
          </DbFormItem>
        </DbCard>
      </BkForm>
      <template #action>
        <BkButton
          class="w-88"
          :disabled="!formDataChanged"
          :loading="isSubmitting"
          theme="primary"
          @click="handleSubmit">
          {{ t('提交') }}
        </BkButton>
        <BkButton
          class="ml-8 w-88"
          :disabled="!formDataChanged"
          @click="handleReset">
          {{ t('重置') }}
        </BkButton>
        <BkButton
          class="ml-8 w-88"
          @click="handleCancel">
          {{ t('取消') }}
        </BkButton>
      </template>
    </SmartAction>
  </BkLoading>
</template>
<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';
  import { useRoute, useRouter } from 'vue-router';

  import { create as createOpenarea, getDetail, update as updateOpenarea } from '@services/source/openarea';

  import { useBeforeClose, useMarkChanged } from '@hooks';

  import { ClusterTypes, TicketTypes } from '@common/const';

  import { messageSuccess } from '@utils';

  import ConfigRule from './components/config-rule/Index.vue';
  import PermissionRule from './components/permission-rule/Index.vue';
  import SourceCluster from './components/source-cluster/Index.vue';

  type CreateOpenareaParams = ServiceParameters<typeof createOpenarea>;

  const { t } = useI18n();

  // 标记所在内容（弹层内或页面上）已编辑
  const markChanged = useMarkChanged();
  const router = useRouter();
  const route = useRoute();
  const handleBeforeClose = useBeforeClose();

  const isEditMode = route.name === 'TendbClusterOpenareaTemplateEdit';

  const getSmartActionOffsetTarget = () => document.querySelector('.bk-form-content');

  const formRef = useTemplateRef('form');

  const sourceClusterRef = ref<InstanceType<typeof SourceCluster>>();
  const configRuleRef = ref<InstanceType<typeof ConfigRule>>();
  const permissionRuleRef = ref<InstanceType<typeof PermissionRule>>();

  const isSubmitting = ref(false);
  const permissionRules = ref<number[]>([]);
  const formDataChanged = ref(false);
  // 详情回填和重置属于程序化同步，不算用户编辑
  let isSyncingForm = false;

  const genDefaultValue = () => ({
    config_name: '',
    config_rules: [] as ServiceReturnType<typeof getDetail>['config_rules'],
    source_cluster_id: 0,
  });

  const formData = reactive(genDefaultValue());

  const isSourceDeleted = ref(false);

  const sourceClusterRules = [
    {
      message: () => (isSourceDeleted.value ? t('源集群已被删除，请重新选择') : t('请选择源集群')),
      trigger: 'change',
      validator: (value: number) => value > 0 && !isSourceDeleted.value,
    },
  ];

  // 编辑态获取模版详情
  const { loading: isDetailLoading, run: fetchTemplateDetail } = useRequest(getDetail, {
    manual: true,
    async onSuccess(data) {
      isSyncingForm = true;
      try {
        formData.config_name = data.config_name;
        formData.source_cluster_id = data.source_cluster_id;
        formData.config_rules = data.config_rules;
        isSourceDeleted.value = data.is_source_cluster_decommissioned;

        sourceClusterRef.value?.set({
          domain: data.source_cluster.immute_domain || data.source_cluster_snapshot.immute_domain,
          type: (data.source_cluster.cluster_type || data.cluster_type) as ClusterTypes,
        });

        permissionRules.value = data.related_authorize;
        await nextTick();
      } finally {
        isSyncingForm = false;
      }
    },
  });

  watch(
    formData,
    () => {
      if (isSyncingForm) return;
      markChanged();
      formDataChanged.value = true;
    },
    {
      deep: true,
    },
  );

  if (isEditMode) {
    fetchTemplateDetail({
      id: Number(route.params.id),
    });
  }

  const handleSubmit = async () => {
    if (isSubmitting.value) return;
    isSubmitting.value = true;

    try {
      const [configRule] = await Promise.all([configRuleRef.value?.getValue(), formRef.value?.validate()]);

      if (!configRule) {
        isSubmitting.value = false;
        return;
      }

      const params: { id: number } & CreateOpenareaParams = {
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        id: isEditMode ? Number(route.params.id) : 0,
        ...formData,
        cluster_type: sourceClusterRef.value?.get().type,
        config_rules: configRule,
        related_authorize: permissionRules.value,
      };

      const handler = isEditMode ? updateOpenarea : createOpenarea;
      await handler(params);

      messageSuccess(isEditMode ? t('编辑成功') : t('新建成功'));
      window.changeConfirm = false;
      router.push({ name: TicketTypes.TENDBCLUSTER_OPEN_AREA });
    } finally {
      isSubmitting.value = false;
    }
  };

  const handleChangeCluster = () => {
    isSourceDeleted.value = false;
    // SourceCluster 不会主动触发表单项校验，选中集群后手动清掉提交时留下的错误态
    if (formData.source_cluster_id) {
      formRef.value?.clearValidate('source_cluster_id');
    }
    configRuleRef.value?.reset();
    permissionRuleRef.value?.reset();
  };

  const handleReset = async () => {
    isSyncingForm = true;
    try {
      Object.assign(formData, genDefaultValue());
      sourceClusterRef.value?.reset();
      configRuleRef.value?.reset();
      permissionRuleRef.value?.reset();
      await nextTick();
    } finally {
      window.changeConfirm = false;
      formDataChanged.value = false;
      isSyncingForm = false;
    }
  };

  const handleCancel = async () => {
    const result = await handleBeforeClose();
    if (!result) return;
    window.changeConfirm = false;
    router.push({
      name: TicketTypes.TENDBCLUSTER_OPEN_AREA,
    });
  };

  defineExpose({
    routerBack() {
      router.push({
        name: TicketTypes.TENDBCLUSTER_OPEN_AREA,
      });
    },
  });
</script>
<style lang="less">
  .openarea-template-create {
    .bk-form-label {
      font-size: 12px;
    }
  }
</style>
