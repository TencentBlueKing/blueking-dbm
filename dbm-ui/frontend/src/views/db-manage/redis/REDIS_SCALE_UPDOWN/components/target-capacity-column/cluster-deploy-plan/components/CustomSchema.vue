<template>
  <DbFormItem
    :label="t('后端存储规格')"
    property="spec.spec_id"
    required>
    <SpecSelector
      ref="specSelectorRef"
      v-model="targetInfo.spec.spec_id"
      :biz-id="cluster.bk_biz_id"
      :cloud-id="cluster.bk_cloud_id"
      cluster-type="redis"
      :machine-type="specClusterMachineMap[cluster.cluster_type]"
      style="width: 314px"
      @update:model-value="handleSpecChange" />
  </DbFormItem>
  <DbFormItem
    :label="t('资源标签')"
    property="labels"
    required
    :rules="resourceTagRules">
    <ResourceTagSelector
      ref="resourceTagSelector"
      v-model="targetInfo.labels"
      style="width: 314px"
      @change="handleTesourceTagChange" />
  </DbFormItem>
  <DbFormItem
    :label="t('数量')"
    property="groupNum"
    required
    :rules="groupNumRules">
    <DbInput
      v-model="groupNum"
      :allow-empty-value="false"
      clearable
      :min="minGroupNum"
      show-clear-only-hover
      style="width: 314px"
      type="number"
      @change="handleChangeGroupNum" />
    <span class="input-desc">{{ t('组') }}</span>
  </DbFormItem>
  <DbFormItem
    :label="t('单机分片数')"
    property="shardNum"
    required>
    <DbInput
      v-model="targetInfo.shardNum"
      :allow-empty-value="false"
      clearable
      :disabled="!isTendisplus"
      :min="1"
      show-clear-only-hover
      style="width: 314px"
      type="number" />
  </DbFormItem>
  <DbFormItem
    :label="t('集群分片数')"
    :required="false">
    <DbInput
      v-model="targetInfo.clusterShardNum"
      :allow-empty-value="false"
      disabled
      :placeholder="t('自动生成')"
      style="width: 314px"
      type="number" />
  </DbFormItem>
  <DbFormItem
    :label="t('总容量')"
    :required="false">
    <DbInput
      v-model="targetInfo.capacity"
      :allow-empty-value="false"
      disabled
      :placeholder="t('自动生成')"
      style="width: 314px"
      type="number" />
    <span class="input-desc">G</span>
  </DbFormItem>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import type { UnwrapRef } from 'vue';
  import type { ComponentExposed } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';

  import type RedisModel from '@services/model/redis/redis';

  import { ClusterTypes } from '@common/const';

  import ResourceTagSelector from '@views/db-manage/common/apply-items/ResourceTagSelector.vue';
  import SpecSelector from '@views/db-manage/common/apply-items/SpecSelector.vue';
  import { specClusterMachineMap } from '@views/db-manage/redis/common/const';

  import { type TargetInfo } from '../Index.vue';

  interface Props {
    cluster: RedisModel;
  }

  interface Emits {
    (e: 'spec-change', value: UnwrapRef<typeof targetInfo>): void;
    (e: 'label-change', value: UnwrapRef<typeof targetInfo>['labels']): void;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();
  const targetInfo = defineModel<TargetInfo>({ required: true });

  const { t } = useI18n();

  const specSelectorRef = ref<ComponentExposed<typeof SpecSelector>>();
  const resourceTagSelector = useTemplateRef('resourceTagSelector');

  const groupNum = ref('');

  /**
   * 非Tendisplus集群（≠PredixyTendisplusCluster）
    - 规格 ---  默认值：集群现在用的规格（可变）
    - 数量  n 组 ----  rediscluster ：默认留空（最小 3），tendisCache， tendisSSD 默认留空（最小1）
    - 单机分片数 = 集群分片数/ 数量n组，自动计算
    - 集群分片数，固定为源集群分片数

    Tendisplus集群（＝PredixyTendisplusCluster）
    - 规格 ---  默认值：集群现在用的规格 （可变）
    - 数量  n 组 ---- 默认留空（最小3）
    - 单机分片数 默认带出来当前集群的值，但是可以改变
    - 集群分片数 = 单机分片数 * 数量 n 组； （自动计算）
   */
  const isTendisplus = computed(() => props.cluster.cluster_type === ClusterTypes.PREDIXY_TENDISPLUS_CLUSTER);
  const minGroupNum = computed(() => {
    // Tendisplus、rediscluster 默认留空（最小 3）
    if (
      [ClusterTypes.PREDIXY_REDIS_CLUSTER, ClusterTypes.PREDIXY_TENDISPLUS_CLUSTER].includes(props.cluster.cluster_type)
    ) {
      return 3;
    }
    // tendisCache， tendisSSD 默认留空（最小 1）
    return 1;
  });

  const groupNumRules = [
    {
      message: t('组数不能为空'),
      trigger: 'change',
      validator: () => !!groupNum.value,
    },
    {
      message: t('必须要能除尽总分片数'),
      trigger: 'change',
      validator: (value: number) => (isTendisplus.value ? true : targetInfo.value.clusterShardNum % value === 0),
    },
  ];

  const resourceTagRules = [
    {
      message: t('请选择资源标签'),
      required: true,
      trigger: 'change',
      validator: () => resourceTagSelector.value?.validate(),
    },
  ];

  const fetchUpdateInfo = () => {
    setTimeout(() => {
      // 单机分片数是否为整数
      if (targetInfo.value.shardNum % 1 !== 0) {
        return;
      }
      const data = specSelectorRef.value!.getData();
      if (_.isEmpty(data)) {
        return;
      }
      targetInfo.value.spec = data;
      targetInfo.value.capacity = Math.floor(targetInfo.value.groupNum * data.capacity);
      emits('spec-change', targetInfo.value);
    });
  };

  const handleSpecChange = (value: number | string) => {
    if (!value) {
      return;
    }
    fetchUpdateInfo();
  };

  const handleTesourceTagChange = (value: UnwrapRef<typeof targetInfo>['labels']) => {
    emits('label-change', value);
  };

  const handleChangeGroupNum = (value: string) => {
    if (!value) {
      return;
    }
    targetInfo.value.groupNum = Number(value);
  };

  watch(
    () => [targetInfo.value.groupNum, targetInfo.value.shardNum],
    () => {
      if (isTendisplus.value) {
        targetInfo.value.clusterShardNum = targetInfo.value.shardNum * targetInfo.value.groupNum;
      } else {
        targetInfo.value.shardNum = targetInfo.value.clusterShardNum / targetInfo.value.groupNum;
      }
      fetchUpdateInfo();
    },
  );

  onMounted(() => {
    if (props.cluster.id) {
      Object.assign(targetInfo.value, {
        capacity: props.cluster.cluster_capacity,
        clusterShardNum: props.cluster.cluster_shard_num,
        clusterStats: props.cluster.cluster_stats,
        groupNum: props.cluster.machine_pair_cnt,
        shardNum: props.cluster.cluster_shard_num / props.cluster.machine_pair_cnt,
        spec: props.cluster.cluster_spec,
      });
    }
  });
</script>

<style lang="less" scoped>
  .input-desc {
    padding-left: 12px;
    font-size: 12px;
    line-height: 20px;
    color: #63656e;
  }
</style>
