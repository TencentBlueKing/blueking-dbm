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
  <div class="cluster-tag-manage-page">
    <div class="header-action mb-16">
      <AuthButton
        action-id="resource_tag_manage"
        :biz-id="bizId"
        class="operation-btn"
        theme="primary"
        @click="handleCreate">
        {{ t('新建') }}
      </AuthButton>
      <AuthButton
        action-id="resource_tag_manage"
        :biz-id="bizId"
        class="operation-btn"
        :disabled="!hasSelected"
        @click="handleBatchDelete">
        {{ t('批量删除') }}
      </AuthButton>
      <DbQuickSearch
        v-model="searchValue"
        class="search-selector"
        :data="searchSelectData" />
    </div>
    <DbTable
      ref="tableRef"
      :data-source="listClusterTag"
      row-key="id"
      :rowspan-and-colspan="rowspanAndColspan"
      @request-success="handleRequestSuccess">
      <TableColumn
        col-key="key"
        :min-width="350"
        :title="t('标签键')">
        <template #default="{ row: data }: { row: RowData }">
          <div
            class="tag-key-column-main"
            @click="() => handleToggleRowExpand(data.key)">
            <TextOverflowLayout>
              <template #prepend>
                <BkCheckbox
                  v-bk-tooltips="{
                    disabled: !isKeyApplied(data.key),
                    content: t('已被应用，无法删除'),
                  }"
                  class="mr-8"
                  :disabled="isKeyApplied(data.key)"
                  :model-value="selectedMap[data.key]"
                  @change="(checked: boolean) => handleChooseKey(checked, data.key)" />
                <DbIcon
                  v-if="rowMergeCountMap[data.key]?.count > 1"
                  class="toggle-icon"
                  :class="{ 'is-open': toggleInfoMap[data.key] }"
                  type="down-shape" />
              </template>
              <span :style="{ paddingLeft: rowMergeCountMap[data.key]?.count > 1 ? '0px' : '20px' }">{{
                data.key
              }}</span>
              <template #append>
                <BkPopConfirm
                  ext-cls="append-tag-pop-confirm-main"
                  :title="t('追加标签')"
                  trigger="click"
                  :width="430"
                  @after-hidden="handlecancelAppendTagValue"
                  @confirm="handleConfirmAppendTagValue">
                  <template #content>
                    <div class="append-tag-main">
                      <div class="title-main">{{ t('标签值') }}</div>
                      <TagValueInput
                        v-model="appendTagValues"
                        class="mt-6" />
                    </div>
                  </template>
                  <BkButton
                    class="append-btn"
                    :class="{ 'is-always-show': appendTagVisableMap[data.id] }"
                    size="small"
                    @click.stop="() => handleClickAppend(data.key, data.id)">
                    {{ t('追加标签值') }}
                  </BkButton>
                </BkPopConfirm>
              </template>
            </TextOverflowLayout>
          </div>
        </template>
      </TableColumn>
      <TableColumn
        col-key="value"
        :min-width="450"
        :title="t('标签值')">
        <template #default="{ row: data }: { row: RowData }">
          <TagBlock
            v-if="isCollapsed(data.key)"
            :data="generateRowsTags(data.key)" />
          <EditableCell
            v-else
            :data="data.value"
            :show-edit="!data.clusters.length"
            @success="(value: string) => handleEditSingleValueSuccess(data, value)" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="clusters"
        :min-width="300"
        :title="t('绑定的集群')">
        <template #default="{ row: data }: { row: RowData }">
          <div class="bind-cluster-column-main">
            <BkButton
              v-if="calcTagClusters(data)"
              v-bk-tooltips="tagClustersToolTip(data)"
              text
              theme="primary">
              {{ calcTagClusters(data) }}
            </BkButton>
            <span v-else>0</span>
            <DbIcon
              v-if="calcTagClusters(data)"
              v-bk-tooltips="tagClustersToolTip(data)"
              class="copy-icon"
              type="copy"
              @click="() => execCopy(tagClustersToolTip(data))" />
          </div>
        </template>
      </TableColumn>
      <TableColumn
        col-key="creator"
        ellipsis
        :title="t('创建人')"
        :width="160">
        <template #default="{ row: data }">
          <bk-user-display-name :user-id="data.creator" />
        </template>
      </TableColumn>
      <TableColumn
        col-key="createAtDisplay"
        :min-width="200"
        :title="t('创建时间')">
      </TableColumn>
      <TableColumn
        col-key="row-operation"
        fixed="right"
        :title="t('操作')"
        :width="120">
        <template #default="{ row: data }: { row: RowData }">
          <AuthButton
            v-if="calcTagClusters(data)"
            v-bk-tooltips="{
              disabled: !data.permission.resource_tag_manage || !calcKeyRelatedClusters(data.key).length,
              content: t('绑定的集群不为 0 ，不能删除'),
            }"
            action-id="resource_tag_manage"
            disabled
            :permission="data.permission.resource_tag_manage"
            text
            theme="primary">
            {{ t('删除') }}
          </AuthButton>
          <BkPopConfirm
            v-else
            :confirm-config="{
              theme: 'danger',
            }"
            ext-cls="delete-tag-pop-confirm-main"
            :title="
              rowMergeCountMap[data.key]?.count === 1
                ? t('确定删除该标签？')
                : isCollapsed(data.key)
                  ? t('确认删除该标签键下所有标签？')
                  : t('确认删除该标签值？')
            "
            trigger="click"
            :width="280"
            @confirm="handleConfirmDeleteTag">
            <template #content>
              <div class="delete-tag-main">
                <div class="content-main">
                  <div class="key-main">
                    <span>{{
                      rowMergeCountMap[data.key]?.count === 1
                        ? t('标签')
                        : isTagKey(data.key)
                          ? t('标签键')
                          : t('标签值')
                    }}</span>
                    <span class="ml-4 mr-4">:</span>
                  </div>
                  <div class="value-main">
                    <span v-if="isCollapsed(data.key)">{{ data.key }}</span>
                    <DbTag v-else>{{ `${data.key} : ${data.value}` }}</DbTag>
                  </div>
                </div>
                <div>{{ t('删除操作无法撤回，请谨慎操作！') }}</div>
              </div>
            </template>
            <AuthButton
              action-id="resource_tag_manage"
              :permission="data.permission.resource_tag_manage"
              text
              theme="primary"
              @click="() => handleDeleteTag(data.key, data.id)">
              {{ t('删除') }}
            </AuthButton>
          </BkPopConfirm>
        </template>
      </TableColumn>
    </DbTable>
  </div>
  <DbDialog
    class="create-tag-dialog-main"
    :is-show="isCreateTagDialogShow"
    :quick-close="false"
    render-directive="if"
    :title="t('新建标签')"
    :width="660"
    @closed="handleClose">
    <CreateTag
      ref="createTagRef"
      :existed-keys="existedKeyList" />
    <template #footer>
      <div class="footer-wrapper">
        <BkButton
          class="mr-8"
          :loading="confirmLoading"
          theme="primary"
          @click="handleConfirm">
          {{ t('确定') }}
        </BkButton>
        <BkButton @click="handleClose">
          {{ t('取消') }}
        </BkButton>
      </div>
    </template>
  </DbDialog>
</template>

<script setup lang="tsx">
  import { InfoBox } from 'bkui-vue';
  import type { PrimaryTableProps } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { batchCreateTags, deleteTag, listClusterTag, updateTag } from '@services/source/tag';

  import { tagValueRegex } from '@common/regex';

  import { type Props as QuickSearchProps } from '@components/db-quick-search/bk-quick-search/Index.vue';
  import DbTable from '@components/db-table/IndexNew.vue';
  import TagBlock from '@components/tag-block/Index.vue';
  import TextOverflowLayout from '@components/text-overflow-layout/Index.vue';

  import { execCopy, messageError, messageSuccess } from '@utils';

  import TagValueInput from './components/add-tag/components/key-value-mode/components/key-value-pair/components/TagValueInput.vue';
  import CreateTag from './components/add-tag/Index.vue';
  import EditableCell from './components/EditableCell.vue';

  type RowData = ServiceReturnType<typeof listClusterTag>['results'][number];

  const { t } = useI18n();

  const createTagRef = ref<InstanceType<typeof CreateTag>>();
  const tableRef = ref();
  const isCreateTagDialogShow = ref(false);
  const searchValue = ref<Record<string, string>>({});
  const selectedMap = ref<Record<string, boolean>>({});
  const appendTagValues = ref<string[]>([]);
  const toggleInfoMap = ref<Record<string, boolean>>({});
  const existedKeyList = ref<Set<string>>(new Set());
  const appendTagVisableMap = ref<Record<number, boolean>>({});

  const rowMergeCountMap = ref<
    Record<
      string,
      {
        count: number;
        index: number;
      }
    >
  >({});

  const searchSelectData: QuickSearchProps['data'] = [
    {
      id: 'key',
      name: t('标签键'),
      type: 'multiple-input',
    },
    {
      id: 'value',
      name: t('标签值'),
      type: 'multiple-input',
    },
  ];
  const bizId = window.PROJECT_CONFIG.BIZ_ID;

  let tableData: RowData[] = [];
  let currentKey = '';
  // 单行删除的标签 id：直接记 id，不再用 slot 的 rowIndex 反查 tableData，避免合并行 / 数据刷新后下标错位删错行
  let currentRowId = 0;

  const hasSelected = computed(() => Object.keys(selectedMap.value).length > 0);

  // 依赖展开状态生成新的函数引用，触发表格重新计算单元格合并
  const rowspanAndColspan = computed<NonNullable<PrimaryTableProps['rowspanAndColspan']>>(() => {
    const toggleSnapshot = { ...toggleInfoMap.value };
    const mergeMap = rowMergeCountMap.value;
    return ({ colIndex, row, rowIndex }) => {
      const key = (row as RowData).key;
      const mergeInfo = mergeMap[key];
      if (!mergeInfo || mergeInfo.count < 2 || mergeInfo.index !== rowIndex) {
        return {};
      }
      // 展开状态下只合并「标签键」列，其余列逐行展示
      if (toggleSnapshot[key] && colIndex > 0) {
        return {};
      }
      return { rowspan: mergeInfo.count };
    };
  });

  const { run: runDelete } = useRequest(deleteTag, {
    manual: true,
    onSuccess() {
      fetchData();
      messageSuccess(t('删除成功'));
    },
  });

  const { run: runUpdate } = useRequest(updateTag, {
    manual: true,
    onSuccess() {
      fetchData();
      messageSuccess(t('更新成功'));
    },
  });

  const { loading: confirmLoading, run: runBatchCreate } = useRequest(batchCreateTags, {
    manual: true,
    onSuccess() {
      handleClose();
      fetchData();
      messageSuccess(t('新建标签成功'));
    },
  });

  watch(searchValue, () => {
    fetchData();
  });

  const isKeyApplied = (key: string) => {
    const sameKeyList = tableData.filter((item) => item.key === key);
    return !!sameKeyList.find((item) => item.clusters.length > 0);
  };

  const tagClustersToolTip = (data: RowData) =>
    isCollapsed(data.key)
      ? calcKeyRelatedClusters(data.key).join('\n')
      : data.clusters.map((item) => item.domain).join('\n');

  const isCollapsed = (key: string) => !toggleInfoMap.value[key] && rowMergeCountMap.value[key]?.count > 1;

  const isTagKey = (key: string) => isCollapsed(key) || rowMergeCountMap.value[key]?.count === 1;

  const calcKeyRelatedClusters = (key: string) => {
    const sameKeyList = tableData.filter((item) => item.key === key);
    return sameKeyList.reduce<string[]>((results, item) => {
      results.push(...item.clusters.map((cluster) => cluster.domain));
      return results;
    }, []);
  };

  const calcTagClusters = (data: RowData) =>
    isCollapsed(data.key) ? calcKeyRelatedClusters(data.key).length : data.clusters.length;

  const generateRowsTags = (key: string) =>
    tableData.reduce<string[]>((results, item) => {
      if (item.key === key) {
        results.push(item.value);
      }
      return results;
    }, []);

  const handleChooseKey = (checked: boolean, key: string) => {
    if (checked) {
      selectedMap.value[key] = checked;
      return;
    }

    delete selectedMap.value[key];
  };

  // 直接用 slot 给的行数据，不用 rowIndex 反查 tableData，避免下标与数据不一致时改错行
  const handleEditSingleValueSuccess = (rowData: RowData, value: string) => {
    Object.assign(rowData, { value });
    runUpdate({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      id: rowData.id,
      type: 'cluster',
      value,
    });
  };

  const handleClickAppend = (key: string, id: number) => {
    currentKey = key;
    appendTagVisableMap.value = {
      [id]: true,
    };
  };

  const handleConfirmAppendTagValue = () => {
    if (!appendTagValues.value.length) {
      return;
    }

    if (appendTagValues.value.some((item) => !tagValueRegex.test(item))) {
      messageError(t('标签值为1-100个字符，支持英文字母、数字或汉字，中划线(-)，下划线(_)，点(.)'));
      return;
    }

    runBatchCreate({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      tags: appendTagValues.value.map((value) => ({
        key: currentKey,
        value,
      })),
      type: 'cluster',
    });
    appendTagValues.value = [];
  };

  const handlecancelAppendTagValue = () => {
    appendTagValues.value = [];
    appendTagVisableMap.value = {};
  };

  const handleDeleteTag = (key: string, id: number) => {
    currentKey = key;
    currentRowId = id;
  };

  const handleConfirmDeleteTag = () => {
    let ids: number[] = [];
    if (!toggleInfoMap.value[currentKey] && rowMergeCountMap.value[currentKey].count >= 1) {
      ids = tableData.reduce<number[]>((results, item) => {
        if (item.key === currentKey) {
          results.push(item.id);
        }
        return results;
      }, []);
    } else {
      ids = [currentRowId];
    }
    runDelete({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      ids,
    });
  };

  const handleRequestSuccess = (data: ServiceReturnType<typeof listClusterTag>) => {
    const dataList = data.results;
    tableData = dataList;
    existedKeyList.value = dataList.reduce<Set<string>>((results, item) => {
      results.add(item.key);
      return results;
    }, new Set());

    const keysMergeMap: typeof rowMergeCountMap.value = {};
    const nextToggleInfoMap: Record<string, boolean> = {};
    dataList.forEach((item, index) => {
      if (keysMergeMap[item.key]) {
        keysMergeMap[item.key].count += 1;
      } else {
        nextToggleInfoMap[item.key] = false;
        keysMergeMap[item.key] = {
          count: 1,
          index,
        };
      }
    });
    toggleInfoMap.value = nextToggleInfoMap;
    rowMergeCountMap.value = keysMergeMap;
    // 删除 / 追加后列表刷新，已不存在或已被应用（不可删除）的标签键要从选中里剔除，
    // 否则「批量删除」仍可点，且会按残留的键发出空删除请求、提示成功却什么都没删
    selectedMap.value = Object.fromEntries(
      Object.entries(selectedMap.value).filter(([key]) => keysMergeMap[key] && !isKeyApplied(key)),
    );
  };

  const handleToggleRowExpand = (key: string) => {
    toggleInfoMap.value = {
      ...toggleInfoMap.value,
      [key]: !toggleInfoMap.value[key],
    };
    // tdesign 只在 data / columns 变化时重算 rowspan，需重建表格让展开态生效
    nextTick(() => tableRef.value?.updateTableKey());
  };

  const fetchData = () => {
    tableRef.value.fetchData({
      ...searchValue.value,
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      limit: -1,
      offset: 0,
      ordering: 'key',
      type: 'cluster',
    });
  };

  const handleBatchDelete = () => {
    InfoBox({
      cancelText: t('取消'),
      class: 'batch-delete-wrapper',
      confirmButtonTheme: 'danger',
      confirmText: t('删除'),
      content: (
        <div class='tag-manage-batch-delete-wrapper'>
          <div class='tag-wrapper'>
            <div class='tag'>{t('标签键')}:</div>
            <div class='content'>{Object.keys(selectedMap.value).join(',')}</div>
          </div>
          <div class='tips'>{t('删除后将无法恢复，请谨慎操作')}</div>
        </div>
      ),
      onConfirm: () => {
        const targetKeys = Object.keys(selectedMap.value);
        const ids = tableData.reduce<number[]>((result, item) => {
          if (targetKeys.includes(item.key)) {
            result.push(item.id);
          }
          return result;
        }, []);
        // 选中的标签键都已不存在时不发空删除请求
        if (!ids.length) {
          return;
        }
        runDelete({
          bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
          ids,
        });
      },
      title: t('确认批量删除n个标签键？', { n: Object.keys(selectedMap.value).length }),
      width: 480,
    });
  };

  const handleCreate = () => {
    isCreateTagDialogShow.value = true;
  };

  const handleClose = () => {
    isCreateTagDialogShow.value = false;
  };

  const handleConfirm = () => {
    const inputData = createTagRef.value!.getValue();
    if (!inputData) {
      return;
    }

    const tags = Object.entries(inputData).reduce<
      {
        key: string;
        value: string;
      }[]
    >((results, item) => {
      const [key, valueList] = item;
      valueList.forEach((value) => {
        results.push({
          key,
          value,
        });
      });
      return results;
    }, []);

    runBatchCreate({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      tags,
      type: 'cluster',
    });
  };

  onMounted(() => {
    fetchData();
  });
</script>

<style lang="less" scoped>
  :deep(.table-row) {
    .tag-box {
      display: flex;
      align-items: center;

      .tag-content {
        display: flex;
        align-items: center;
      }

      .operation-icon {
        margin-left: 7.5px;
        color: #3a84ff;
        cursor: pointer;
        visibility: hidden;
      }
    }

    &:hover .tag-box .operation-icon {
      visibility: visible;
    }
  }

  .cluster-tag-manage-page {
    .header-action {
      display: flex;

      .operation-btn {
        width: 88px;
        margin-right: 8px;
      }

      .search-selector {
        width: 560px;
        height: 32px;
        margin-left: auto;
      }
    }
  }
</style>

<style lang="less">
  .tag-manage-batch-delete-wrapper {
    .tag-wrapper {
      display: flex;
      font-size: 14px;

      .tag {
        text-align: left;
      }

      .content {
        margin-left: 14px;
        color: #313238;
        text-align: left;
        word-break: break-all;
        flex: 1;
      }
    }

    .tips {
      padding: 12px 16px;
      margin-top: 16px;
      font-size: 14px;
      text-align: left;
      background: #f5f6fa;
      border-radius: 2px;
    }
  }

  .append-tag-pop-confirm-main {
    .append-tag-main {
      margin-bottom: 16px;

      .title-main {
        position: relative;

        &::after {
          position: absolute;
          top: 2px;
          left: 40px;
          color: #ea3636;
          content: '*';
        }
      }
    }

    .bk-pop-confirm-title {
      font-size: 16px;
    }

    .bk-pop-confirm-footer {
      button {
        width: 64px;
      }
    }
  }

  .tag-key-column-main {
    display: flex;
    align-items: center;
    cursor: pointer;

    &:hover {
      .append-btn {
        display: block;
      }
    }

    .append-btn {
      position: absolute;
      display: none;
      margin-left: 16px;

      &.is-always-show {
        display: block;
      }
    }

    .toggle-icon {
      margin-right: 8px;
      transform: rotate(-90deg);

      &.is-open {
        transform: rotate(0deg);
      }
    }
  }

  .bind-cluster-column-main {
    display: flex;
    align-items: center;

    &:hover {
      .copy-icon {
        display: block;
      }
    }

    .copy-icon {
      display: none;
      margin-left: 4px;
      font-size: 12px;
      color: #3a84ff;
      cursor: pointer;
    }
  }

  .delete-tag-pop-confirm-main {
    .delete-tag-main {
      margin-bottom: 12px;
      color: #63656e;

      .content-main {
        display: flex;
        margin-bottom: 4px;
        align-items: center;

        .value-main {
          color: #313238;
        }
      }
    }

    .bk-pop-confirm-title {
      font-size: 16px;
    }

    .bk-pop-confirm-footer {
      button {
        width: 64px;
      }
    }
  }

  .create-tag-dialog-main {
    .bk-modal-wrapper {
      max-height: 30vh;

      .bk-modal-body {
        .bk-modal-content {
          max-height: calc(80vh - 100px) !important;
          overflow-y: auto;
        }
      }

      .footer-wrapper {
        button {
          width: 64px;
        }
      }
    }
  }
</style>
