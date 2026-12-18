<template>
  <div>
    <BkAlert
      closable
      theme="info"
      :title="t('数据迁移：数据同步复制到新集群')" />
    <DbInput
      v-model.trim="searchKeyword"
      :placeholder="t('请输入集群名称')"
      style="width: 500px; margin-top: 16px"
      @change="handelChange" />
    <BkLoading :loading="isLoading">
      <PrimaryTable
        class="mt-16"
        :data="renderData"
        row-key="id">
        <TableColumn
          col-key="source_cluster_domain"
          fixed="left"
          :min-width="220"
          :title="t('源集群')" />
        <TableColumn
          col-key="target_cluster_domain"
          fixed="left"
          :min-width="220"
          :title="t('目标集群')">
          <!-- 后端 target_cluster_domain 实际返回域名数组（一条记录可对应多个目标集群），默认渲染会显示成 JSON 字面量 -->
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <div
              v-for="domain in ([] as string[]).concat(rowData.target_cluster_domain)"
              :key="domain">
              {{ domain || '--' }}
            </div>
          </template>
        </TableColumn>
        <TableColumn
          col-key="dtsModeText"
          :min-width="180"
          :title="t('迁移类型')" />
        <TableColumn
          col-key="tagetDb"
          :min-width="180"
          :title="t('迁移 DB')">
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <DbTag
              v-for="item in rowData.tagetDb"
              :key="item">
              {{ item }}
            </DbTag>
          </template>
        </TableColumn>
        <TableColumn
          col-key="ignore_db_list"
          :min-width="180"
          :title="t('忽略 DB')">
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <DbTag
              v-for="item in rowData.ignore_db_list"
              :key="item">
              {{ item }}
            </DbTag>
            <span v-if="rowData.ignore_db_list.length < 1">--</span>
          </template>
        </TableColumn>
        <TableColumn
          col-key="ticket_id"
          :min-width="100"
          :title="t('关联单据')">
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <RouterLink
              target="_blank"
              :to="{
                name: 'bizTicketManage',
                params: {
                  ticketId: rowData.ticket_id,
                },
              }">
              {{ rowData.ticket_id }}
            </RouterLink>
          </template>
        </TableColumn>
        <TableColumn
          col-key="status"
          :min-width="180"
          :title="t('状态')">
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <span
              :class="{ 'rotate-loading': rowData.isRunning }"
              style="display: inline-block; line-height: 0; vertical-align: middle">
              <DbIcon
                svg
                :type="MigrateRecordModel.statusIconMap[rowData.status]" />
            </span>
            <span
              class="ml-4"
              style="vertical-align: middle">
              {{ MigrateRecordModel.statusTextMap[rowData.status] }}
            </span>
          </template>
        </TableColumn>
        <TableColumn
          col-key="createAtDisplay"
          :min-width="250"
          :title="t('创建时间')" />
        <TableColumn
          col-key="operation"
          fixed="right"
          :title="t('操作')"
          :width="150">
          <template #default="{ row: rowData }: { row: MigrateRecordModel }">
            <span
              v-bk-tooltips="{
                content: rowData.forcedTerminationDisableTips,
                disabled: !rowData.forcedTerminationDisableTips,
              }">
              <DbPopconfirm
                :confirm-handler="() => handleForcedTermination(rowData)"
                :content="t('强制终止后将不可恢复_请确认操作')"
                :title="t('确认强制终止')">
                <BkButton
                  :disabled="Boolean(rowData.forcedTerminationDisableTips)"
                  text
                  theme="primary">
                  {{ t('强制终止') }}
                </BkButton>
              </DbPopconfirm>
            </span>
            <span
              v-bk-tooltips="{
                content: rowData.terminateSynceDisableTips,
                disabled: !rowData.terminateSynceDisableTips,
              }">
              <DbPopconfirm
                :confirm-handler="() => handleStopSync(rowData)"
                :content="t('断开同步后将不可恢复_请确认操作')"
                :title="t('确认断开同步')">
                <BkButton
                  class="ml-8"
                  :disabled="Boolean(rowData.terminateSynceDisableTips)"
                  text
                  theme="primary">
                  {{ t('断开同步') }}
                </BkButton>
              </DbPopconfirm>
            </span>
          </template>
        </TableColumn>
      </PrimaryTable>
      <div
        v-if="pagination.count > 0"
        class="data-migrate-record-footer">
        <DbPagination
          v-bind="pagination"
          :layout="['total', 'limit', 'list']"
          :model-value="pagination.current"
          @change="handleChangePage"
          @limit-change="handleChangeLimit" />
      </div>
    </BkLoading>
  </div>
</template>
<script setup lang="tsx">
  import { InfoBox } from 'bkui-vue';
  import { ref } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';
  import { useRouter } from 'vue-router';

  import MigrateRecordModel from '@services/model/sqlserver/migrate-record';
  import { forceFailedMigrate, getList, manualTerminateSync } from '@services/source/sqlserverMigrate';

  import { useDefaultPagination } from '@hooks';

  import { messageSuccess } from '@utils';

  const { t } = useI18n();
  const router = useRouter();

  // 后端 query_migrate_records 不分页、返回全量记录，这里做前端分页，避免一次性渲染全部行
  const pagination = ref(useDefaultPagination());

  const searchKeyword = ref('');

  const {
    data,
    loading: isLoading,
    run: fetchList,
  } = useRequest(getList, {
    onSuccess(list) {
      pagination.value.count = list.length;
      // 搜索或操作后刷新，结果集可能变短，旧页码会切出空数组，越界时回到第一页
      const { current, limit } = pagination.value;
      if ((current - 1) * limit >= list.length) {
        pagination.value.current = 1;
      }
    },
  });

  const renderData = computed(() => {
    const { current, limit } = pagination.value;
    const startIndex = (current - 1) * limit;
    return (data.value || []).slice(startIndex, startIndex + limit);
  });

  const handleChangePage = (value: number) => {
    pagination.value.current = value;
  };

  const handleChangeLimit = (value: number) => {
    pagination.value.limit = value;
    pagination.value.current = 1;
  };

  const handelChange = (value: string) => {
    pagination.value.current = 1;
    fetchList({
      // DbInput 不再内置 trim，@change 事件入参是原始值
      cluster_name: value.trim(),
    });
  };

  const handleForcedTermination = (data: MigrateRecordModel) =>
    forceFailedMigrate({
      dts_id: data.id,
    }).then(() => {
      messageSuccess(t('操作成功'));
      fetchList({
        cluster_name: searchKeyword.value,
      });
    });

  const handleStopSync = (data: MigrateRecordModel) =>
    manualTerminateSync({
      dts_id: data.id,
      ticket_id: data.ticket_id,
    }).then((data) => {
      fetchList({
        cluster_name: searchKeyword.value,
      });

      const { href } = router.resolve({
        name: 'SelfServiceMyTickets',
        query: {
          id: data.ticket_id,
        },
      });
      InfoBox({
        content: () => (
          <div>
            提交成功，请可前往“
            <a
              href={href}
              target='_blank'>
              单据
            </a>
            ”确认执行
          </div>
        ),
        onConfirm() {
          window.open(href);
        },
        title: t('操作成功'),
        type: 'success',
      });
    });
</script>
<style lang="less" scoped>
  .data-migrate-record-footer {
    display: flex;
    margin-top: 12px;
    justify-content: flex-end;
  }
</style>
