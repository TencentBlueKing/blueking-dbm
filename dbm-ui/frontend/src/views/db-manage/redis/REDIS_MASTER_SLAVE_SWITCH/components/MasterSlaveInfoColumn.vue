<template>
  <EditableColumn
    :label="t('待切换的 Master 实例')"
    :loading="loading"
    readonly
    :width="200">
    <EditableBlock :placeholder="t('输入主机后自动生成')">
      <div
        v-for="(masterInstanceItem, masterInstanceIndex) in modelValue?.master_instances"
        :key="masterInstanceIndex">
        {{ masterInstanceItem }}
      </div>
    </EditableBlock>
  </EditableColumn>
  <EditableColumn
    :label="t('待切换的从库主机')"
    :loading="loading"
    readonly
    :width="200">
    <EditableBlock :placeholder="t('输入主机后自动生成')">
      {{ modelValue?.slave_ip }}
    </EditableBlock>
  </EditableColumn>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { queryMachineInstancePair } from '@services/source/redisToolbox';

  const modelValue = defineModel<{
    bk_cloud_id: number;
    ip: string;
    master_instances: string[];
    slave_ip: string;
  }>();

  const { t } = useI18n();

  const { loading, run: runQueryMachineInstancePair } = useRequest(queryMachineInstancePair, {
    manual: true,
    onSuccess(pairResult) {
      const { bk_cloud_id: bkCloudId, ip } = modelValue.value!;
      const machine = `${bkCloudId}:${ip}`;
      // 主机没有任何主从关系时后端返回空对象（或不含该 key），清空展示而不是抛错
      const machineInfo = pairResult.machines?.[machine];
      if (!machineInfo?.related_pair_instances) {
        modelValue.value!.master_instances = [];
        modelValue.value!.slave_ip = '';
        return;
      }

      // 后端以本机为 key 时 update 的是对端机器信息，ip 即从库主机；related_pair_instances 为本机实例
      modelValue.value!.master_instances = machineInfo.related_pair_instances.map((item) => item.instance);
      modelValue.value!.slave_ip = machineInfo.ip;
    },
  });

  watch(
    () => [modelValue.value?.bk_cloud_id, modelValue.value?.ip],
    () => {
      if (modelValue.value) {
        const { bk_cloud_id: bkCloudId, ip } = modelValue.value;
        if (bkCloudId !== undefined && ip) {
          runQueryMachineInstancePair({ machines: [`${bkCloudId}:${ip}`] });
        }
      }
    },
    {
      immediate: true,
    },
  );
</script>
