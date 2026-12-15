<template>
  <div class="my-collect-main">
    <BkInput
      v-model="searchValue"
      class="input-main"
      :class="{ 'is-no-input': !searchValue }"
      clearable
      @clear="handleSearch"
      @enter="handleSearch" />
    <PrimaryTable
      class="table-main"
      :data="tableData"
      height="100%"
      row-class-name="my-collect-table-row-class"
      row-key="name"
      @cell-click="handleCellClick">
      <TableColumn
        col-key="name"
        :min-width="200"
        :sorter="handleSort"
        :title="t('名称')">
        <template #default="{ row: data }: { row: IDataRow }">
          <div class="my-collect-name-main">
            <div class="icon-main">
              <DbIcon
                v-if="data.is_top"
                class="favorite-item"
                type="pinned"
                @click="() => handleCancelPinned(data.name)" />
              <DbIcon
                v-else
                class="favorite-item unfavorite-icon"
                type="dingzhu"
                @click="() => handleClickPin(data.name)" />
            </div>
            <div class="name-display">{{ data.name }}</div>
          </div>
        </template>
      </TableColumn>
      <TableColumn
        col-key="operation"
        :title="t('操作')"
        :width="120">
        <template #default="{ row: data }: { row: IDataRow }">
          <BkPopConfirm
            :confirm-config="{
              theme: 'danger',
            }"
            :confirm-text="t('删除')"
            :content="t('删除操作无法撤回，请谨慎操作！')"
            :title="t('确认删除该收藏？')"
            trigger="click"
            width="280"
            @confirm="() => handleDelete(data.name)">
            <BkButton
              class="mr-8"
              text
              theme="primary">
              {{ t('删除') }}
            </BkButton>
          </BkPopConfirm>
          <BkPopConfirm
            :title="t('重命名')"
            trigger="click"
            width="340"
            @confirm="() => handleClickRename(data.name)">
            <template #content>
              <div class="my-collection-rename-main">
                <div class="collect-title">
                  {{ t('条件名称') }}
                </div>
                <AutoFocusInput
                  v-model="sqlName"
                  class="mt-6 mb-18" />
              </div>
            </template>
            <BkButton
              text
              theme="primary">
              {{ t('重命名') }}
            </BkButton>
          </BkPopConfirm>
        </template>
      </TableColumn>
    </PrimaryTable>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import type { TableRowData } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { upsertProfile } from '@services/source/profile';

  import { DBTypes } from '@common/const';

  import { messageError } from '@utils';

  import type { SqlProfile } from '../Index.vue';

  import AutoFocusInput from './AutoFocusInput.vue';

  interface Props {
    dbType?: DBTypes;
    sqlProfile?: SqlProfile;
  }

  interface Emits {
    (e: 'change'): void;
    (e: 'chooseSql', sql: string): void;
  }

  type IDataRow = SqlProfile[string][number];

  const props = withDefaults(defineProps<Props>(), {
    dbType: DBTypes.MYSQL,
    sqlProfile: undefined,
  });

  const emits = defineEmits<Emits>();

  let tableDataRaw: IDataRow[] = [];

  const { t } = useI18n();

  const tableData = ref<IDataRow[]>([]);
  const searchValue = ref('');
  const sqlName = ref('');

  const { run: updateProfile } = useRequest(upsertProfile, {
    manual: true,
    onSuccess() {
      emits('change');
    },
  });

  watch(
    () => props.sqlProfile,
    () => {
      if (props.sqlProfile) {
        tableDataRaw = props.sqlProfile[props.dbType];
        tableData.value = _.cloneDeep(tableDataRaw);
      }
    },
    {
      immediate: true,
    },
  );

  const handleCellClick = (data: { row: TableRowData }) => {
    emits('chooseSql', data.row.sql);
  };

  const handleSearch = () => {
    if (searchValue.value) {
      const regex = new RegExp(searchValue.value);
      tableData.value = tableDataRaw.filter((item) => regex.test(item.name));
      return;
    }

    tableData.value = _.cloneDeep(tableDataRaw);
  };

  /**
   * 置顶 / 取消置顶 / 删除 / 重命名都在全集上操作：
   * tableData 可能是搜索后的子集（或被表格排序打乱），upsertProfile 是整条覆盖，提交子集会丢掉未命中搜索的收藏。
   * 收藏名在同一 dbType 下唯一（新增与重命名都校验），按 name 定位
   */
  const cloneRawWithIndex = (name: string) => {
    const list = _.cloneDeep(tableDataRaw);
    return { index: list.findIndex((item) => item.name === name), list };
  };

  const handleCancelPinned = (name: string) => {
    const { index, list } = cloneRawWithIndex(name);
    const [item] = list.splice(index, 1);
    item.is_top = false;
    const notPinnedIndex = list.findIndex((item) => !item.is_top);
    // 其余都是置顶项时放到末尾
    list.splice(notPinnedIndex === -1 ? list.length : notPinnedIndex, 0, item);
    handleUpdateProfile(list);
  };

  const handleClickPin = (name: string) => {
    const { index, list } = cloneRawWithIndex(name);
    const [item] = list.splice(index, 1);
    item.is_top = true;
    list.unshift(item);
    handleUpdateProfile(list);
  };

  const handleClickRename = (name: string) => {
    if (!sqlName.value) {
      messageError(t('收藏名称不能为空'));
      return;
    }

    const nameList = props.sqlProfile![props.dbType].map((item) => item.name);
    if (nameList.includes(sqlName.value)) {
      sqlName.value = '';
      messageError(t('收藏名称已存在'));
      return;
    }

    const { index, list } = cloneRawWithIndex(name);
    list[index].name = sqlName.value;
    handleUpdateProfile(list);
  };

  const handleSort = (a: TableRowData, b: TableRowData) => a.name.localeCompare(b.name);

  const handleUpdateProfile = (data: IDataRow[]) => {
    // 先本地更新全集并按搜索条件重新过滤，接口成功后父组件会重新拉取覆盖
    tableDataRaw = data;
    handleSearch();
    updateProfile({
      label: 'SQL',
      values: {
        ...props.sqlProfile,
        [props.dbType]: data,
      },
    });
  };

  const handleDelete = (name: string) => {
    const { index, list } = cloneRawWithIndex(name);
    list.splice(index, 1);
    handleUpdateProfile(list);
  };
</script>
<style lang="less">
  .my-collect-main {
    display: flex;
    width: 100%;
    height: calc(100% - 40px);
    padding: 12px;
    background-color: #282829;
    flex-direction: column;

    :deep(.bk-input--default) {
      border-color: #6e6365;

      &.is-focused {
        border-color: #3a84ff;
      }
    }

    .input-main {
      margin-bottom: 12px;

      &.is-no-input {
        :deep(.bk-input--text) {
          &::placeholder {
            color: #63656e;
          }
        }
      }

      :deep(.bk-input--suffix-icon) {
        background-color: #232324;
      }

      :deep(.bk-input--text) {
        color: #c4c6cc;
        background-color: #232324;
      }
    }

    .table-main {
      height: calc(100% - 48px);

      .t-table__header {
        th {
          background-color: #3d3d3d;
          background-image: none !important;

          &:hover {
            background-color: #474747 !important;
          }
        }

        .t-table__cell--title {
          color: #eaebf0;
        }
      }

      .t-table__content {
        background-color: #282829 !important;

        &::-webkit-scrollbar {
          width: 6px;
          height: 6px;
          background: #282829;
          border-radius: 3px;

          &:hover {
            width: 10px;
            height: 10px;
            border-radius: 5px;
          }
        }

        &::-webkit-scrollbar-thumb {
          background: #f0f5ff;
          border-radius: 3px;
          opacity: 40%;
        }

        &::-webkit-scrollbar-track {
          background: #282829;
        }
      }
    }
  }

  .my-collect-table-row-class {
    cursor: pointer;
    background-color: #282829;

    &:hover {
      background-color: #333 !important;

      .my-collect-name-main {
        .icon-main {
          .unfavorite-icon {
            display: block;
          }
        }
      }
    }

    td {
      color: #c4c6cc;
      border-bottom: solid 1px #3d3d3d;
    }
  }

  .my-collect-name-main {
    position: relative;
    display: flex;
    width: 100%;
    align-items: center;

    .icon-main {
      position: absolute;
      left: -15px;
      display: flex;
      width: 10px;
      align-items: center;

      .favorite-item {
        color: #979ba5;
      }

      .unfavorite-icon {
        display: none;
      }
    }

    .unfavorite-icon {
      display: none;
    }

    .name-display {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      flex: 1;
    }
  }

  .my-collection-rename-main {
    .collect-title {
      position: relative;

      &::after {
        position: absolute;
        top: 2px;
        left: 54px;
        color: #ea3636;
        content: '*';
      }
    }
  }
</style>
