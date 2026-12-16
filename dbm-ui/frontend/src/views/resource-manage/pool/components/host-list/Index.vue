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
  <div
    ref="pageRef"
    class="resource-pool-list-page">
    <div
      ref="searchBoxRef"
      class="resource-pool-list-search">
      <SearchBox
        ref="searchRef"
        :applied="searchParams"
        :for-biz="curBizId"
        :is-business="type === ResourcePool.business"
        :search="handleSearch">
        <template #actions>
          <template v-if="type === ResourcePool.public">
            <AuthButton
              action-id="resource_pool_manage"
              :disabled="selectionHostIdList.length < 1"
              theme="primary"
              @click="handleShowBatchConvertToBusiness">
              {{ t('转入业务资源池') }}
            </AuthButton>
          </template>
          <template v-else>
            <DbDropdown :disabled="selectionHostIdList.length < 1">
              <BkButton :disabled="selectionHostIdList.length < 1">
                {{ t('批量操作') }}
                <DbIcon type="down-big" />
              </BkButton>
              <template #content>
                <DbDropdownMenu>
                  <AuthTemplate action-id="resource_pool_manage">
                    <DbDropdownItem @click="() => handleShowBatchAssign()">
                      {{ t('重新设置资源归属') }}
                    </DbDropdownItem>
                    <DbDropdownItem
                      :class="isSelectedGlobalResource || !isSelectedSameBiz ? 'disabled-cls' : ''"
                      @click="() => handleShowBatchAddTags()">
                      {{ t('添加资源标签') }}
                    </DbDropdownItem>
                    <DbDropdownItem
                      v-if="type === ResourcePool.business"
                      @click="handleShowBatchCovertToPublic">
                      {{ t('退回公共资源池') }}
                    </DbDropdownItem>
                    <DbDropdownItem @click="() => handleShowBatchSetting()"> {{ t('设置主机属性') }} </DbDropdownItem>
                    <DbDropdownItem @click="() => handleShowBatchMoveToFaultPool()">
                      {{ t('转入故障池') }}
                    </DbDropdownItem>
                    <DbDropdownItem
                      v-if="type !== ResourcePool.business"
                      @click="handleShowBatchMoveToRecyclePool">
                      {{ t('转入待回收池') }}
                    </DbDropdownItem>
                    <DbDropdownItem @click="handleShowBatchUndoImport"> {{ t('撤销导入') }} </DbDropdownItem>
                  </AuthTemplate>
                </DbDropdownMenu>
              </template>
            </DbDropdown>
          </template>
          <DbDropdown>
            <BkButton
              class="ml-8"
              style="width: 80px">
              {{ t('复制') }}
              <DbIcon type="down-big" />
            </BkButton>
            <template #content>
              <DbDropdownMenu>
                <DbDropdownItem @click="handleCopySelectHost">
                  {{ t('已选 IP') }}
                </DbDropdownItem>
                <DbDropdownItem @click="handleCopyAllHost">
                  {{ copyAllHostText }}
                </DbDropdownItem>
                <DbDropdownItem @click="handleCopyAllAbnormalHost">
                  {{ t('所有异常 IP') }}
                </DbDropdownItem>
              </DbDropdownMenu>
            </template>
          </DbDropdown>
          <DbDropdown>
            <BkButton
              class="ml-8"
              style="width: 80px">
              {{ t('导出') }}
              <DbIcon type="down-big" />
            </BkButton>
            <template #content>
              <DbDropdownMenu>
                <AuthTemplate action-id="resource_pool_manage">
                  <DbDropdownItem @click="handleExportAll">
                    {{ isFilter ? t('导出所有（筛选后）') : t('导出所有（全量）') }}
                  </DbDropdownItem>
                  <DbDropdownItem
                    :class="{ 'disabled-cls': selectionHostIdList.length === 0 }"
                    @click="handleExportSelected">
                    {{ t('导出已选') }}
                  </DbDropdownItem>
                </AuthTemplate>
              </DbDropdownMenu>
            </template>
          </DbDropdown>
          <BkButton
            class="ml-8"
            @click="handleRefresh">
            <DbIcon
              class="mr-4"
              type="refresh" />
            {{ t('刷新数据') }}
          </BkButton>
          <RouterLink
            class="ml-8"
            target="_blank"
            :to="{
              name: props.type === ResourcePool.global ? 'ticketPlatformManage' : 'bizTicketManage',
              query: {
                ticket_type_search: `ticket_type__in#${TicketTypes.RESOURCE_IMPORT}`,
                ticket_type__in: TicketTypes.RESOURCE_IMPORT,
              },
            }">
            <AuthButton action-id="resource_manage">
              <DbIcon type="history-2" />
              <span class="ml-4">{{ t('导入记录') }}</span>
            </AuthButton>
          </RouterLink>
        </template>
      </SearchBox>
    </div>
    <DbTable
      ref="tableRef"
      :bk-ui-settings="settings"
      class="db-instance-table"
      :container-height="tableContentHeight"
      :data-source="dataSource"
      releate-url-query
      row-class-name="my-row-cls"
      row-key="bk_host_id"
      selectable
      :style="isSearchPreparing ? { pointerEvents: 'none' } : undefined"
      @bk-ui-settings-change="updateTableSettings"
      @request-success="handleRequestSuccess"
      @selection="handleSelection">
      <TableColumn
        col-key="ip"
        fixed="left"
        :min-width="130"
        title="IP">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['hosts']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            title="IP" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="bk_cloud_name"
        :title="t('管控区域')"
        :width="100">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['bk_cloud_ids']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('管控区域')" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="agent_status"
        :title="t('Agent 状态')"
        :width="100">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['agent_status']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('Agent 状态')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">
          <HostAgentStatus :data="row.agent_status" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="status"
        :title="t('资源状态')"
        :width="100">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['status']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('资源状态')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">
          {{ row.resourceStatusDisplay }}
        </template>
      </TableColumn>
      <TableColumn
        col-key="resourceOwner"
        :title="t('资源归属')"
        :width="450">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="
              type === ResourcePool.global ? ['for_biz', 'resource_type', 'label_names'] : ['resource_type', 'label_names']
            "
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('资源归属')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">
          <BkPopover
            disable-outside-click
            placement="top"
            :popover-delay="[300, 0]"
            theme="light">
            <template #content>
              <div class="resource-owner-tips">
                <strong>{{ t('所属业务') }}：</strong>
                <div class="resource-owner-tips-values mb-10">
                  <DbTag :theme="row.for_biz.bk_biz_id ? 'success' : undefined">
                    {{ row.forBizDisplay }}
                  </DbTag>
                </div>
                <strong>{{ t('所属DB') }}</strong>
                <div class="resource-owner-tips-values mb-10">
                  <DbTag :theme="row.resource_type && row.resource_type !== 'PUBLIC' ? 'success' : undefined">
                    {{ row.resourceTypeDisplay }}
                  </DbTag>
                </div>
                <template v-if="row.labels.length > 0">
                  <strong>{{ t('资源标签') }}</strong>
                  <div class="resource-owner-tips-values mb-10">
                    <DbTag
                      v-for="item in row.labels"
                      :key="item.name">
                      {{ item.name }}
                    </DbTag>
                  </div>
                </template>
              </div>
            </template>
            <div class="resource-owner-wrapper">
              <ResourceHostOwner
                class="resource-owner"
                :data="row" />
              <AuthButton
                v-if="props.type !== ResourcePool.public"
                action-id="resource_pool_manage"
                :permission="row.permission.resource_pool_manage"
                text
                @click="() => handleEdit(row)">
                <DbIcon
                  class="operation-icon"
                  type="edit" />
              </AuthButton>
            </div>
          </BkPopover>
        </template>
      </TableColumn>
      <TableColumn
        col-key="city"
        :title="t('地域')"
        :width="80">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['city']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('地域')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">{{ row.city || '--' }}</template>
      </TableColumn>
      <TableColumn
        col-key="sub_zone"
        :title="t('园区')"
        :width="90">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['subzone_ids']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('园区')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">{{ row.sub_zone || '--' }}</template>
      </TableColumn>
      <TableColumn
        col-key="rack_id"
        :title="t('机架')"
        :width="80">
        <template #default="{ row }: { row: DbResourceModel }">{{ row.rack_id || '--' }}</template>
      </TableColumn>
      <TableColumn
        col-key="same_svr_owner_count"
        sorter
        :title="t('同母机台数')"
        :width="100">
        <template #default="{ row }: { row: DbResourceModel }">
          <span>{{ row.sameHostCountDisplay }} </span>
          <BkButton
            v-if="row.bk_svr_owner_asset_id && row.same_svr_owner_count > 0"
            v-bk-tooltips="t('复制同母机 IP')"
            class="same-host-copy-icon ml-4"
            text
            theme="primary"
            @click="handleCopySameHost(row)">
            <DbIcon type="copy" />
          </BkButton>
        </template>
      </TableColumn>
      <!-- <TableColumn
        col-key="os_type"
        :title="t('操作系统类型')"
        :width="120">
        <template #default="{ row }: { row: DbResourceModel }">{{ row.os_type || '--' }}</template>
      </TableColumn> -->
      <TableColumn
        col-key="os_name"
        :title="t('操作系统名称')"
        :width="150">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['os_names']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('操作系统名称')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">{{ row.os_name || '--' }}</template>
      </TableColumn>
      <TableColumn
        col-key="device_class"
        :min-width="130"
        :title="t('机型')">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['device_class']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('机型')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">{{ row.device_class || '--' }}</template>
      </TableColumn>
      <TableColumn
        col-key="bk_cpu"
        :title="t('CPU（核）')">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['cpu']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('CPU（核）')" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="bkMemText"
        :min-width="90"
        :title="t('内存（G）')">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['mem']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('内存（G）')" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="total_data_storage_cap"
        :title="t('数据盘容量（G）')"
        :width="120">
        <template #title>
          <HeaderFilter
            :applied="searchParams"
            :fields="['disk']"
            :get-context="getHeaderContext"
            :loading="isSearchPreparing"
            :search="handleHeaderSearch"
            :title="t('数据盘容量（G）')" />
        </template>
        <template #default="{ row }: { row: DbResourceModel }">
          <DiskPopInfo
            :data="row.storage_device"
            trigger="click">
            <span style="line-height: 40px; color: #3a84ff; cursor: pointer">
              {{ row.total_data_storage_cap || 0 }}
            </span>
          </DiskPopInfo>
        </template>
      </TableColumn>
      <TableColumn
        col-key="createTimeDisplay"
        :title="t('转入时间')"
        :width="180" />
      <TableColumn
        col-key="operator"
        :title="t('转入人')"
        :width="120">
        <template #default="{ row }: { row: DbResourceModel }">
          <bk-user-display-name :user-id="row.operator" />
        </template>
      </TableColumn>
    </DbTable>
    <BatchSetting
      v-model:is-show="isShowBatchSetting"
      :selected="selectionList"
      @success="handleRefresh" />
    <BatchCovertToPublic
      v-model:is-show="isShowBatchCovertToPublic"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchAddTags
      v-model:is-show="isShowBatchAddTags"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchMoveToRecyclePool
      v-model:is-show="isShowBatchMoveToRecyclePool"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchMoveToFaultPool
      v-model:is-show="isShowBatchMoveToFaultPool"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchUndoImport
      v-model:is-show="isShowBatchUndoImport"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchConvertToBusiness
      v-model:is-show="isShowBatchConvertToBusiness"
      :biz-id="currentBizId"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <BatchAssign
      v-model:is-show="isShowBatchAssign"
      :selected="selectionList"
      @refresh="handleRefresh" />
    <UpdateAssign
      v-model:is-show="isShowUpdateAssign"
      :edit-data="curEditData"
      @refresh="handleRefresh" />
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import DbResourceModel from '@services/model/db-resource/DbResource';
  import { fetchList, fetchSameSvrOwnerIps, resourceExport } from '@services/source/dbresourceResource';

  import { useTableSettings, useUrlSearch } from '@hooks';

  import { useGlobalBizs } from '@stores';

  import { TicketTypes } from '@common/const';
  import { UserPersonalSettings } from '@common/const/userPersonalSettings';

  import DbIcon from '@components/db-icon';
  import DbTable from '@components/db-table/IndexNew.vue';
  import DiskPopInfo from '@components/disk-pop-info/DiskPopInfo.vue';
  import HostAgentStatus from '@components/host-agent-status/Index.vue';
  import ResourceHostOwner from '@components/resource-host-owner/Index.vue';

  import { execCopy, messageWarn } from '@utils';

  import { useResizeObserver } from '@vueuse/core';

  import { ResourcePool } from '../../type';

  import BatchAddTags from './components/batch-add-tags/Index.vue';
  import BatchAssign from './components/batch-assign/Index.vue';
  import BatchConvertToBusiness from './components/batch-convert-to-business/Index.vue';
  import BatchCovertToPublic from './components/batch-covert-to-public/Index.vue';
  import BatchMoveToFaultPool from './components/batch-move-to-fault-pool/Index.vue';
  import BatchMoveToRecyclePool from './components/batch-move-to-recycle-pool/Index.vue';
  import BatchSetting from './components/batch-setting/Index.vue';
  import BatchUndoImport from './components/batch-undo-import/Index.vue';
  import HeaderFilter from './components/HeaderFilter.vue';
  import SearchBox from './components/search-box/Index.vue';
  import { normalizeSearch, type SearchParams, toRequestParams } from './components/search-box/search';
  import UpdateAssign from './components/update-assign/Index.vue';

  interface Props {
    type?: ResourcePool;
  }

  const props = withDefaults(defineProps<Props>(), {
    type: ResourcePool.global,
  });

  const { t } = useI18n();
  const { currentBizId } = useGlobalBizs();
  const route = useRoute();
  const { getSearchParams } = useUrlSearch();
  const tableContentHeight = ref(window.innerHeight - 320);

  const { settings, updateTableSettings } = useTableSettings(UserPersonalSettings.RESOURCE_POOL_HOST_LIST_SETTINGS, {
    disabled: ['ip'],
  });

  // 前端 col-key → 后端导出 id 映射（resourceOwner 拆分为 3 列）
  const colKeyToExportIds: Record<string, string[]> = {
    agent_status: ['agent_status'],
    bk_cloud_name: ['bk_cloud_name'],
    bk_cpu: ['bk_cpu'],
    bkMemText: ['bk_mem'],
    city: ['city'],
    createTimeDisplay: ['create_time'],
    device_class: ['device_class'],
    ip: ['ip'],
    operator: ['operator'],
    os_name: ['os_name'],
    rack_id: ['rack_id'],
    resourceOwner: ['bk_biz_name', 'resource_type', 'labels'],
    same_svr_owner_count: ['same_svr_owner_count'],
    sub_zone: ['sub_zone'],
    total_data_storage_cap: ['total_data_storage_cap'],
  };

  // 后端导出表头定义（id 对齐后端）
  const exportColumnList = computed(() => [
    { id: 'ip', name: 'IP' },
    { id: 'bk_cloud_name', name: t('管控区域') },
    { id: 'agent_status', name: t('Agent 状态') },
    { id: 'bk_biz_name', name: t('所属业务') },
    { id: 'resource_type', name: t('所属DB') },
    { id: 'labels', name: t('资源标签') },
    { id: 'city', name: t('地域') },
    { id: 'sub_zone', name: t('园区') },
    { id: 'rack_id', name: t('机架') },
    { id: 'same_svr_owner_count', name: t('同母机台数') },
    { id: 'os_name', name: t('操作系统名称') },
    { id: 'device_class', name: t('机型') },
    { id: 'bk_cpu', name: t('CPU（核）') },
    { id: 'bk_mem', name: t('内存（G）') },
    { id: 'total_data_storage_cap', name: t('数据盘容量（G）') },
    { id: 'create_time', name: t('转入时间') },
    { id: 'operator', name: t('转入人') },
  ]);

  // 导出表头（order 去掉 hidden，id 对齐后端；无自定义设置时不传，用后端默认）
  const exportHeaders = computed(() => {
    const { hidden, order } = settings.value;
    if (!order || !hidden) return undefined;
    const hiddenIds = new Set(hidden.flatMap((key) => colKeyToExportIds[key] ?? []));
    return order
      .flatMap((key) => colKeyToExportIds[key] ?? [])
      .filter((id) => !hiddenIds.has(id))
      .map((id) => {
        const col = exportColumnList.value.find((item) => item.id === id);
        return { id, name: col?.name };
      });
  });

  const pageRef = useTemplateRef('pageRef');
  const searchBoxRef = useTemplateRef('searchBoxRef');
  const tableRef = useTemplateRef('tableRef');
  const searchRef = useTemplateRef('searchRef');

  const getHeaderContext = () => searchRef.value?.getHeaderContext();
  const handleHeaderSearch = (params: SearchParams) => searchRef.value?.query(params) ?? Promise.resolve(false);

  const isShowBatchSetting = ref(false);
  const isShowBatchCovertToPublic = ref(false);
  const isShowBatchMoveToRecyclePool = ref(false);
  const isShowBatchMoveToFaultPool = ref(false);
  const isShowBatchUndoImport = ref(false);
  const isShowBatchConvertToBusiness = ref(false);
  const isShowBatchAssign = ref(false);
  const isShowUpdateAssign = ref(false);
  const isShowBatchAddTags = ref(false);

  const selectionList = shallowRef<DbResourceModel[]>([]);
  const curEditData = shallowRef<DbResourceModel>({} as DbResourceModel);
  const searchParams = shallowRef<SearchParams>(normalizeSearch(route.query));
  const isSearchPreparing = ref(false);

  const selectionHostIdList = computed(() => selectionList.value.map((selectionItem) => selectionItem.bk_host_id));
  const isSelectedSameBiz = computed(
    () => new Set(selectionList.value.map((item) => item.for_biz.bk_biz_id)).size === 1,
  );
  const isSelectedGlobalResource = computed(() => selectionList.value.some((item) => item.for_biz.bk_biz_id === 0));
  const isFilter = computed(() => Object.keys(searchParams.value).length > 0);

  const curBizId = computed(() => {
    let bizId = undefined;
    switch (props.type) {
      case ResourcePool.business:
        bizId = currentBizId;
        break;
      case ResourcePool.public:
        bizId = 0;
        break;
    }
    return bizId;
  });

  const copyAllHostText = computed(() => {
    return `${t('所有 IP')}（${isFilter.value ? t('筛选后') : t('全量')}）`;
  });

  useResizeObserver([pageRef, searchBoxRef], () => {
    if (!pageRef.value || !searchBoxRef.value || pageRef.value.clientHeight === 0) {
      return;
    }
    // 容器剩余高度包含表格和分页，随窗口及搜索条件区变化同步更新。
    tableContentHeight.value = Math.max(61, pageRef.value.clientHeight - searchBoxRef.value.offsetHeight);
    tableRef.value?.updateTableHeight(tableContentHeight.value);
  });

  type ResourceListData = ServiceReturnType<typeof fetchList>;
  let lastTableParams: ServiceParameters<typeof fetchList> = { limit: 20, offset: 0 };
  let preparedPage: ResourceListData | undefined;
  let requestSuccess: (() => void) | undefined;
  let searchSequence = 0;
  let isActive = true;

  const dataSource = (params: ServiceParameters<typeof fetchList>) => {
    if ((params.limit ?? 20) > 0) {
      lastTableParams = params;
    }
    if (preparedPage) {
      const data = preparedPage;
      preparedPage = undefined;
      return Promise.resolve(data);
    }
    return fetchList({ for_biz: curBizId.value, ...params });
  };

  const fetchData = () => {
    tableRef.value!.fetchData(toRequestParams(searchParams.value));
  };

  const handleRequestSuccess = () => {
    requestSuccess?.();
    requestSuccess = undefined;
  };

  // 先取得新条件的第一页，失败不触碰表格的分页、选中和上次结果。
  const handleSearch = async (params: SearchParams) => {
    const sequence = ++searchSequence;
    isSearchPreparing.value = true;
    try {
      const queryParams = toRequestParams(params);
      const { limit, ...previousParams } = lastTableParams;
      const ordering = 'ordering' in previousParams ? previousParams.ordering : undefined;
      const data = await fetchList({
        for_biz: curBizId.value,
        ...queryParams,
        limit: limit ?? 20,
        offset: 0,
        ...(ordering ? { ordering } : {}),
      });
      if (!isActive || sequence !== searchSequence || !tableRef.value) {
        throw new Error('Resource pool search superseded');
      }
      preparedPage = data;
      searchParams.value = normalizeSearch(params);
      // 已取得的结果交给表格消费，避免成功后再次发起可能失败的请求。
      await new Promise<void>((resolve) => {
        requestSuccess = resolve;
        tableRef.value!.fetchData(queryParams);
      });
    } finally {
      if (sequence === searchSequence) {
        isSearchPreparing.value = false;
      }
    }
  };

  /**
   * 列表当前的排序参数。DbTable 开启了 releate-url-query，排序变化后会把 ordering 写回 URL，
   * 复制全部、导出全部要带上它，否则结果顺序与表格看到的不一致
   */
  const getSortParams = () => {
    const { ordering } = getSearchParams();
    return ordering ? { ordering } : {};
  };

  // 批量设置
  const handleShowBatchSetting = () => {
    isShowBatchSetting.value = true;
  };

  // 复制所有主机
  const handleCopyAllHost = () => {
    fetchList({
      for_biz: curBizId.value,
      limit: -1,
      offset: 0,
      ...toRequestParams(searchParams.value),
      ...getSortParams(),
    }).then((data) => {
      if (!data.results.length) {
        messageWarn(t('暂无可复制 IP'));
        return;
      }
      const ipList = data.results.map((item) => item.ip);
      execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
    });
  };

  // 复制已选主机
  const handleCopySelectHost = () => {
    const ipList = selectionList.value.map((item) => item.ip);
    execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
  };

  // 复制所有异常主机
  const handleCopyAllAbnormalHost = () => {
    fetchList({
      for_biz: curBizId.value,
      limit: -1,
      offset: 0,
      ...toRequestParams(searchParams.value),
      ...getSortParams(),
    }).then((data) => {
      if (!data.results.length) {
        messageWarn(t('暂无可复制 IP'));
        return;
      }
      const ipList = data.results.reduce<string[]>((result, item) => {
        if (!item.agent_status) {
          result.push(item.ip);
        }
        return result;
      }, []);
      execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
    });
  };

  // 复制、导出与列表请求保持同一资源池范围（业务池为当前业务，公共池为 0）
  // for_biz 写在搜索参数前面：全局池搜索栏选了「所属业务」时以搜索值为准
  const handleExportAll = () => {
    resourceExport({
      for_biz: curBizId.value,
      ...(isFilter.value ? toRequestParams(searchParams.value) : {}),
      ...getSortParams(),
      headers: exportHeaders.value,
      limit: -1,
      offset: 0,
    });
  };

  const handleExportSelected = () => {
    if (selectionHostIdList.value.length === 0) {
      return;
    }
    resourceExport({
      headers: exportHeaders.value,
      hosts: selectionList.value.map((item) => item.ip).join(','),
      limit: -1,
      offset: 0,
    });
  };

  const handleSelection = (_keys: string[], list: DbResourceModel[]) => {
    selectionList.value = list;
  };

  const handleShowBatchCovertToPublic = () => {
    isShowBatchCovertToPublic.value = true;
  };

  const handleShowBatchMoveToRecyclePool = () => {
    isShowBatchMoveToRecyclePool.value = true;
  };

  const handleShowBatchMoveToFaultPool = () => {
    isShowBatchMoveToFaultPool.value = true;
  };

  const handleShowBatchUndoImport = () => {
    isShowBatchUndoImport.value = true;
  };

  const handleShowBatchConvertToBusiness = () => {
    isShowBatchConvertToBusiness.value = true;
  };

  const handleShowBatchAddTags = () => {
    if (isSelectedGlobalResource.value) {
      messageWarn(t('仅业务资源支持添加标签'));
      return;
    }
    if (!isSelectedSameBiz.value) {
      messageWarn(t('仅支持同业务的主机批量添加资源标签'));
      return;
    }
    isShowBatchAddTags.value = true;
  };

  const handleShowBatchAssign = () => {
    isShowBatchAssign.value = true;
  };

  const handleEdit = (data: DbResourceModel) => {
    isShowUpdateAssign.value = true;
    curEditData.value = data;
  };

  const handleRefresh = () => {
    if (!isSearchPreparing.value) {
      fetchData();
    }
  };

  // 复制同母机 IP
  const handleCopySameHost = (row: DbResourceModel) => {
    fetchSameSvrOwnerIps({ bk_host_id: row.bk_host_id }).then((res) => {
      const ipList = res.ips;
      if (ipList.length === 0) {
        messageWarn(t('暂无可复制 IP'));
        return;
      }
      execCopy(ipList.join('\n'), t('复制成功，共n条', { n: ipList.length }));
    });
  };

  let hasActivated = false;
  onActivated(() => {
    isActive = true;
    if (!hasActivated) {
      hasActivated = true;
      return;
    }
    const params = normalizeSearch(route.query);
    if (JSON.stringify(toRequestParams(params)) !== JSON.stringify(toRequestParams(searchParams.value))) {
      handleSearch(params).catch(() => {
        // 重新进入时查询失败，保留上次生效的条件和结果。
      });
    } else {
      fetchData();
    }
  });

  onDeactivated(() => {
    isActive = false;
    searchSequence += 1;
    isSearchPreparing.value = false;
    preparedPage = undefined;
    requestSuccess?.();
    requestSuccess = undefined;
  });

  onMounted(() => {
    fetchData();
  });
</script>
<style lang="less">
  .resource-pool-list-page {
    display: flex;
    height: 100%;
    min-height: 0;
    flex-direction: column;

    .resource-pool-list-search {
      display: flow-root;
      flex-shrink: 0;
    }

    .db-instance-table {
      min-height: 0;
    }

    .action-box {
      display: flex;
      align-items: center;

      .search-selector {
        width: 560px;
        height: 32px;
        margin-left: auto;
      }
    }

    .my-row-cls {
      .same-host-copy-icon {
        font-size: 14px;
        color: #3a84ff;
        cursor: pointer;
        visibility: hidden;
      }

      .resource-owner-wrapper {
        display: flex;
        align-items: center;

        .resource-owner {
          display: flex;
          align-items: center;
          overflow: hidden;
        }

        .operation-icon {
          margin-left: 7.5px;
          font-size: 12px;
          color: #3a84ff;
          cursor: pointer;
          visibility: hidden;
        }
      }

      &:hover {
        .operation-icon {
          display: block;
          visibility: visible;
        }

        .same-host-copy-icon {
          visibility: visible;
        }
      }
    }
  }

  .disabled-cls {
    color: #dcdee5 !important;
    cursor: not-allowed !important;
    background-color: #f9fafd !important;
  }

  .resource-owner-tips {
    min-width: 280px;
    padding: 9px 0 0;
    color: #63656e;

    .resource-owner-tips-values {
      margin: 6px 0;
    }
  }
</style>
