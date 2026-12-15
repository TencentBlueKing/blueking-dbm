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
  <div class="doris-detail-host-list">
    <div class="action-box">
      <OperationBtnStatusTips :data="clusterData">
        <AuthButton
          action-id="doris_manage"
          :disabled="clusterData?.operationDisabled"
          :resource="clusterData.id"
          theme="primary"
          @click="handleShowExpansion">
          {{ t('扩容') }}
        </AuthButton>
      </OperationBtnStatusTips>
      <OperationBtnStatusTips :data="clusterData">
        <span v-bk-tooltips="batchShrinkDisabledInfo.tooltips">
          <AuthButton
            action-id="doris_manage"
            class="ml-8"
            :disabled="batchShrinkDisabledInfo.disabled || clusterData?.operationDisabled"
            :resource="clusterData.id"
            @click="handleShowShrink">
            {{ t('缩容') }}
          </AuthButton>
        </span>
      </OperationBtnStatusTips>
      <OperationBtnStatusTips :data="clusterData">
        <span
          v-bk-tooltips="{
            content: t('请先选中节点'),
            disabled: !isBatchReplaceDisabeld,
          }">
          <AuthButton
            action-id="doris_manage"
            class="ml-8"
            :disabled="isBatchReplaceDisabeld || clusterData?.operationDisabled"
            :resource="clusterData.id"
            @click="handleShowReplace">
            {{ t('替换') }}
          </AuthButton>
        </span>
      </OperationBtnStatusTips>
      <DbDropdown
        class="ml-8"
        @hide="() => (isCopyDropdown = false)"
        @show="() => (isCopyDropdown = true)">
        <BkButton>
          {{ t('复制IP') }}
          <DbIcon
            class="action-copy-icon"
            :class="{
              'action-copy-icon--avtive': isCopyDropdown,
            }"
            type="up-big" />
        </BkButton>
        <template #content>
          <DbDropdownMenu class="dropdown-menu-with-button">
            <DbDropdownItem @click="handleCopyAll">
              {{ t('复制所有IP') }}
            </DbDropdownItem>
            <DbDropdownItem @click="handleCopeFailed">
              {{ t('复制异常IP') }}
            </DbDropdownItem>
            <DbDropdownItem @click="handleCopeActive">
              {{ t('复制已选IP') }}
            </DbDropdownItem>
          </DbDropdownMenu>
        </template>
      </DbDropdown>
      <DbQuickSearch
        v-model="quickSearchValue"
        :data="quickSearchData"
        style="flex: 1; max-width: 560px; margin-left: auto" />
    </div>
    <BkAlert
      v-if="clusterData?.operationStatusText"
      class="mb-16"
      theme="warning">
      <I18nT
        keypath="当前集群有xx暂时不能进行其他操作跳转xx查看进度"
        tag="div">
        <span>{{ clusterData?.operationStatusText }}</span>
        <RouterLink
          target="_blank"
          :to="{
            name: 'SelfServiceMyTickets',
            query: {
              id: clusterData?.operationTicketId,
            },
          }">
          {{ t('我的服务单') }}
        </RouterLink>
      </I18nT>
    </BkAlert>
    <DbTable
      ref="hostTableRef"
      :data-source="dataSource"
      :filter-value="quickSearchValue"
      :releate-url-query="false"
      row-key="bk_host_id"
      selectable
      @filter-change="handleFilterChange"
      @selection="handleSelectChange">
      <HostListFieldColumn
        :cluster-id="clusterData.id"
        :cluster-type="clusterData.cluster_type" />
      <TableColumn
        col-key="row-operation"
        fixed="right"
        :title="t('操作')"
        :width="120">
        <template #default="{ row }: { row: DorisMachineModel }">
          <!-- 缩容按钮 -->
          <OperationBtnStatusTips :data="clusterData">
            <span v-bk-tooltips="checkNodeShrinkDisable(row).tooltips">
              <AuthButton
                action-id="doris_manage"
                :disabled="checkNodeShrinkDisable(row).disabled || clusterData?.operationDisabled"
                :permission="clusterData.permission.doris_manage"
                :resource="clusterData.id"
                text
                theme="primary"
                @click="handleShrinkOne(row)">
                {{ t('缩容') }}
              </AuthButton>
            </span>
          </OperationBtnStatusTips>

          <!-- 替换按钮 -->
          <OperationBtnStatusTips :data="clusterData">
            <AuthButton
              action-id="doris_manage"
              class="ml-8"
              :disabled="clusterData?.operationDisabled"
              :permission="clusterData.permission.doris_manage"
              :resource="clusterData.id"
              text
              theme="primary"
              @click="handleReplaceOne(row)">
              {{ t('替换') }}
            </AuthButton>
          </OperationBtnStatusTips>
        </template>
      </TableColumn>
    </DbTable>
    <ClusterExpansion
      v-if="clusterData"
      v-model:is-show="isShowExpandsion"
      :cluster-data="clusterData"
      @change="handleOperationChange" />
    <ClusterShrink
      v-if="clusterData"
      v-model:is-show="isShowShrink"
      :cluster-data="clusterData"
      :machine-list="operationMachineList"
      @change="handleOperationChange" />
    <ClusterReplace
      v-if="clusterData"
      v-model:is-show="isShowReplace"
      :cluster-data="clusterData"
      :machine-list="operationMachineList"
      @change="handleOperationChange" />
  </div>
</template>
<script setup lang="tsx">
  import { useI18n } from 'vue-i18n';

  import DorisDetailModel from '@services/model/doris/doris-detail';
  import DorisMachineModel from '@services/model/doris/doris-machine';

  import { ClusterTypes } from '@common/const';

  import DbTable from '@components/db-table/IndexNew.vue';

  import { HostListFieldColumn, useCopyMachineIp, useHostSearchSelect } from '@views/db-manage/common/cluster-details';
  import OperationBtnStatusTips from '@views/db-manage/common/OperationBtnStatusTips.vue';
  import ClusterExpansion from '@views/db-manage/doris/common/expansion/Index.vue';
  import ClusterReplace from '@views/db-manage/doris/common/replace/Index.vue';
  import ClusterShrink from '@views/db-manage/doris/common/shrink/Index.vue';
  import useClusterMachineList from '@views/db-manage/hooks/useClusterMachineList';

  interface Props {
    activePanel: string;
    clusterData: DorisDetailModel;
  }

  const props = defineProps<Props>();

  const fetchClusterMachineList = useClusterMachineList(ClusterTypes.DORIS);
  const { t } = useI18n();
  const { copyAllIp, copyNotAliveIp } = useCopyMachineIp();

  const hostTableRef = ref<InstanceType<typeof DbTable>>();
  const { initQuickSearchValue, quickSearchData, quickSearchValue } = useHostSearchSelect(ClusterTypes.DORIS, {
    clusterId: props.clusterData.id,
    serviceHandler: () => {
      fetchData();
    },
  });

  watch(
    () => props.activePanel,
    () => {
      initQuickSearchValue();
    },
  );

  const dataSource = (params: Parameters<typeof fetchClusterMachineList>[0]) =>
    fetchClusterMachineList({
      ...params,
      cluster_ids: `${props.clusterData.id}`,
    });

  const checkNodeShrinkDisable = (node: DorisMachineModel) => {
    const options = {
      disabled: false,
      tooltips: {
        content: '',
        disabled: true,
      },
    };

    // follower 节点不支持缩容
    if (node.isFollower) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('节点类型不支持缩容');
    } else {
      // Observer 若存在至少需要2台
      // 温/热 数据节点必选1种以上，每个角色至少需要2台
      // 各角色数量取集群详情的全量节点，表格 getData 只有当前页（且受筛选影响）
      const observerNodeNum = props.clusterData.doris_observer.length;
      const hotNodeNum = props.clusterData.doris_backend_hot.length;
      const warmNodeNum = props.clusterData.doris_backend_warm.length;
      // 缩掉一台后剩 1 台即违规（剩 0 台合法）
      if (node.isObserver && observerNodeNum === 2) {
        options.disabled = true;
        options.tooltips.disabled = false;
        options.tooltips.content = t('Observer 类型节点若存在至少保留两台');
      } else if (node.isHot && (warmNodeNum === 0 || hotNodeNum === 2)) {
        // 没有温节点时热节点不能缩；有温节点时热节点也不能只剩 1 台
        options.disabled = true;
        options.tooltips.disabled = false;
        options.tooltips.content = t('温/热 数据节点必选 1 种以上，每个角色至少需要 2 台');
      } else if (node.isWarm && (hotNodeNum === 0 || warmNodeNum === 2)) {
        options.disabled = true;
        options.tooltips.disabled = false;
        options.tooltips.content = t('温/热 数据节点必选 1 种以上，每个角色至少需要 2 台');
      }
    }

    return options;
  };

  const isShowReplace = ref(false);
  const isShowExpandsion = ref(false);
  const isShowShrink = ref(false);
  const isCopyDropdown = ref(false);

  const operationMachineList = shallowRef<Array<DorisMachineModel>>([]);
  const selectedMachineList = shallowRef<Array<DorisMachineModel>>([]);

  const isBatchReplaceDisabeld = computed(() => selectedMachineList.value.length < 1);

  const batchShrinkDisabledInfo = computed(() => {
    // 1.Follower 为必须，3个节点, 缩容
    // 2.Observer 非必选，若选至少需要2台
    // 3.温/热 数据节点必选1种以上，每个角色至少需要2台

    const options = {
      disabled: false,
      tooltips: {
        content: '',
        disabled: true,
      },
    };
    if (selectedMachineList.value.length < 1) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('请先选中节点');
      return options;
    }
    if (selectedMachineList.value.some((item) => item.isFollower)) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('Follower节点不支持缩容');
      return options;
    }
    // 按缩容后剩余数量校验（只校验本次有缩容的角色）：Observer 存在则至少 2 台；温/热至少保留 1 种，且保留的角色至少 2 台
    const observerShrinkNum = selectedMachineList.value.filter((item) => item.isObserver).length;
    const hotShrinkNum = selectedMachineList.value.filter((item) => item.isHot).length;
    const warmShrinkNum = selectedMachineList.value.filter((item) => item.isWarm).length;
    const observerLeft = props.clusterData.doris_observer.length - observerShrinkNum;
    const hotLeft = props.clusterData.doris_backend_hot.length - hotShrinkNum;
    const warmLeft = props.clusterData.doris_backend_warm.length - warmShrinkNum;
    if (observerShrinkNum > 0 && observerLeft === 1) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('Observer 类型节点若存在至少保留两台');
      return options;
    }
    if (
      (hotShrinkNum > 0 || warmShrinkNum > 0) &&
      (hotLeft + warmLeft === 0 || (hotShrinkNum > 0 && hotLeft === 1) || (warmShrinkNum > 0 && warmLeft === 1))
    ) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('温/热 数据节点必选 1 种以上，每个角色至少需要 2 台');
      return options;
    }

    return options;
  });

  const fetchData = () => {
    hostTableRef?.value?.fetchData({ ...quickSearchValue.value });
  };

  const handleSelectChange = (_key: string[], list: DorisMachineModel[]) => {
    selectedMachineList.value = list;
  };

  const handleOperationChange = () => {
    fetchData();
  };

  // 扩容
  const handleShowExpansion = () => {
    isShowExpandsion.value = true;
  };

  // 复制所有 IP
  const handleCopyAll = () => {
    // 「复制所有 / 异常 IP」按当前筛选条件拉全量，getData 只有当前页
    hostTableRef.value!.fetchAllData<DorisMachineModel>().then((list) => copyAllIp(list));
  };

  // 复制异常 IP
  const handleCopeFailed = () => {
    hostTableRef.value!.fetchAllData<DorisMachineModel>().then((list) => copyNotAliveIp(list));
  };

  // 复制已选 IP
  const handleCopeActive = () => {
    copyAllIp(selectedMachineList.value);
  };

  // 批量缩容
  const handleShowShrink = () => {
    operationMachineList.value = selectedMachineList.value;
    isShowShrink.value = true;
  };

  // 批量扩容
  const handleShowReplace = () => {
    operationMachineList.value = selectedMachineList.value;
    isShowReplace.value = true;
  };
  const handleShrinkOne = (data: DorisMachineModel) => {
    operationMachineList.value = [data];
    isShowShrink.value = true;
  };

  const handleReplaceOne = (data: DorisMachineModel) => {
    operationMachineList.value = [data];
    isShowReplace.value = true;
  };

  const handleFilterChange = (filterValue: Record<string, any>) => {
    quickSearchValue.value = filterValue;
  };
</script>

<style lang="less">
  .doris-detail-host-list {
    padding: 16px 0;

    .action-box {
      display: flex;
      margin-bottom: 16px;

      .action-box-search-select {
        max-width: 360px;
        margin-left: auto;
        flex: 1;
      }
    }

    .action-copy-icon {
      margin-left: 6px;
      color: #979ba5;
      transform: rotateZ(180deg);
      transition: all 0.2s;

      &--avtive {
        transform: rotateZ(0);
      }
    }
  }
</style>
