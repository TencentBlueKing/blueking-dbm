<template>
  <DbDialog
    class="sqlserver-cluster-reset"
    :is-show="isShow"
    theme="primary"
    :title="t('重置集群')"
    @closed="() => (isShow = false)"
    @confirm="handleConfirm">
    <BkAlert
      closable
      theme="warning"
      :title="t('集群的数据将会被全部清空')" />
    <DbForm
      ref="formRef"
      class="reset-form"
      label-width="80"
      :model="formData">
      <BkFormItem
        class="mt-8"
        :label="t('当前域名')">
        {{ props.data.master_domain }}
      </BkFormItem>
      <BkComposeFormItem>
        <BkFormItem
          class="mb-24"
          :label="t('新域名')"
          property="newClusterName"
          :rules="domainRule">
          <div class="new-cluster-name">
            <span class="domain-text mr-4">{{ domainInfo.prefix }}</span>
            <DbInput
              v-model.trim="formData.newClusterName"
              v-bk-tooltips="{
                trigger: 'click',
                theme: 'light',
                placement: 'top',
                content: t('以小写英文字母开头_且只能包含英文字母_数字_连字符'),
              }"
              class="cluster-name-input"
              :placeholder="t('请输入')" />
            <span class="domain-text ml-4">{{ domainInfo.suffix }}</span>
          </div>
        </BkFormItem>
      </BkComposeFormItem>
    </DbForm>
  </DbDialog>
</template>

<script setup lang="ts" generic="T extends SqlServerSingleModel | SqlServerHaModel">
  import { useI18n } from 'vue-i18n';

  import SqlServerHaModel from '@services/model/sqlserver/sqlserver-ha';
  import SqlServerSingleModel from '@services/model/sqlserver/sqlserver-single';

  import { useCreateTicket } from '@hooks';

  import { ClusterTypes, TicketTypes } from '@common/const';
  import { clusterNameSymbolRegx } from '@common/regex';

  import DbForm from '@components/db-form/index.vue';

  export interface Props<C> {
    data: C;
  }

  const props = defineProps<Props<T>>();
  const isShow = defineModel<boolean>('isShow', {
    required: true,
  });
  const { t } = useI18n();

  const { run: createTicketRun } = useCreateTicket(TicketTypes.SQLSERVER_RESET, {
    isToolbox: false,
    onSuccess: () => {
      isShow.value = false;
    },
    successMessage: t('操作提交成功'),
  });

  const domainRule = [
    {
      message: t('必填项'),
      required: true,
      trigger: 'change',
    },
    {
      message: t('最大长度为m', { m: 63 }),
      trigger: 'blur',
      validator: (val: string) => val.length <= 63,
    },
    {
      message: t('以小写英文字母开头_且只能包含英文字母_数字_连字符'),
      trigger: 'blur',
      // ??
      validator: (val: string) => clusterNameSymbolRegx.test(val),
    },
  ];

  const formRef = ref<InstanceType<typeof DbForm>>();
  const formData = reactive({
    newClusterName: '',
  });

  const domainInfo = computed(() => {
    const masterDomain = props.data.master_domain;
    const domainItemList = masterDomain.split('.');

    return {
      prefix: `${domainItemList[0]}.`,
      suffix: `.${domainItemList[2]}.${domainItemList[3]}`,
    };
  });

  const getNewDomain = (domain: string, newClusterName: string) => {
    const domainItemList = domain.split('.');
    domainItemList[1] = newClusterName;
    return domainItemList.join('.');
  };

  const handleConfirm = async () => {
    await formRef.value!.validate();

    const { data } = props;
    const { newClusterName } = formData;
    const infoItem = {
      cluster_id: data.id,
      new_cluster_name: newClusterName,
      new_immutable_domain: getNewDomain(data.master_domain, newClusterName),
    };
    if (data.cluster_type === ClusterTypes.SQLSERVER_HA) {
      Object.assign(infoItem, {
        new_slave_domain: getNewDomain(data.slave_domain, newClusterName),
      });
    }

    createTicketRun({
      bk_biz_id: props.data.bk_biz_id,
      details: {
        infos: [infoItem],
      },
    });
  };
</script>

<style lang="less">
  .sqlserver-cluster-reset {
    .reset-form {
      .bk-form-label,
      .bk-form-content {
        font-size: 12px;
      }

      .new-cluster-name {
        display: flex;

        .cluster-name-input {
          flex: 1;
        }

        .domain-text {
          flex-shrink: 0;
        }
      }
    }
  }
</style>
