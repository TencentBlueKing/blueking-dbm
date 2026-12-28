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
  <BkButton @click="handelShow">
    <DbIcon
      style="margin-right: 3px"
      :type="clusterInfo.domain ? 'edit' : 'add'" />
    <span>{{ clusterInfo.domain ? t('修改集群') : t('添加源集群') }}</span>
  </BkButton>
  <div
    v-if="clusterInfo.domain"
    class="openarea-source-cluster"
    :class="{ 'is-invalid': isInvalid }">
    <span :class="{ 'is-deleted': isInvalid }">{{ clusterInfo.domain }}</span>
    <DbTag
      v-if="isInvalid"
      class="ml-8">
      {{ t('已删除') }}
    </DbTag>
    <DbIcon
      class="delete-icon ml-8"
      type="delete"
      @click="handleDelete" />
  </div>
  <ClusterSelector
    v-model:is-show="isShow"
    :append-mode="false"
    :cluster-types="[ClusterTypes.TENDBCLUSTER]"
    only-one-type
    :selected="selectedCluster"
    :tab-list-config="tabListConfig"
    @change="handelChange" />
</template>

<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';

  import TendbclusterModel from '@services/model/tendbcluster/tendbcluster';

  import { ClusterTypes } from '@common/const';

  import ClusterSelector, { type TabConfig } from '@components/cluster-selector/Index.vue';

  interface Props {
    isInvalid?: boolean;
  }

  defineProps<Props>();

  const emits = defineEmits<Emits>();

  const sourceClusterId = defineModel<number>({
    required: true,
  });

  type Emits = (e: 'change') => void;

  const { t } = useI18n();

  const tabListConfig = {
    [ClusterTypes.TENDBCLUSTER]: {
      multiple: false,
      showPreviewResultTitle: true,
    },
  } as unknown as Record<string, TabConfig>;

  const clusterInfo = ref<{ domain: string; type: ClusterTypes }>({
    domain: '',
    type: ClusterTypes.TENDBCLUSTER,
  });
  const isShow = ref(false);
  const selectedCluster = shallowRef<Record<string, TendbclusterModel[]>>({
    [ClusterTypes.TENDBCLUSTER]: [],
  });

  const handelShow = () => {
    isShow.value = true;
  };

  const handleDelete = () => {
    sourceClusterId.value = 0;
    clusterInfo.value = {
      domain: '',
      type: ClusterTypes.TENDBCLUSTER,
    };
    emits('change');
  };

  const handelChange = (selected: Record<string, TendbclusterModel[]>) => {
    const selectList = Object.keys(selected).reduce(
      (list: TendbclusterModel[], key) => list.concat(...selected[key]),
      [],
    );
    selectedCluster.value = selected;

    const { cluster_type: clusterType, id, master_domain: domain } = selectList[0];
    sourceClusterId.value = id;
    clusterInfo.value = {
      domain,
      type: clusterType,
    };
    emits('change');
  };

  defineExpose({
    get() {
      return clusterInfo.value;
    },
    reset() {
      sourceClusterId.value = 0;
      clusterInfo.value = {
        domain: '',
        type: ClusterTypes.TENDBCLUSTER,
      };
    },
    set(data: { domain: string; type: ClusterTypes }) {
      clusterInfo.value = data;
    },
  });
</script>
<style lang="less" scoped>
  .openarea-source-cluster {
    display: flex;
    margin-top: 12px;
    font-size: 14px;
    align-items: center;

    .is-deleted {
      color: #c4c6cc;
      text-decoration: line-through;
    }

    .delete-icon {
      font-size: 13px;
      color: #3a84ff;
      cursor: pointer;
    }

    &.is-invalid {
      color: #ea3636;
    }
  }
</style>
