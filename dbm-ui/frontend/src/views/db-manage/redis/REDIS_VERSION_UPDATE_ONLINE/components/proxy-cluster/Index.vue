<template>
  <BatchInput
    :config="batchInputConfig"
    @change="handleBatchInput" />
  <EditableTable
    :key="tableKey"
    ref="editableTable"
    class="mt-16 mb-16"
    :model="tableData">
    <EditableRow
      v-for="(item, index) in tableData"
      :key="index">
      <ClusterColumn
        v-model="item.cluster"
        :selected="selected"
        :tab-list-config="tabListConfig"
        @batch-edit="handleClusterBatchEdit" />
      <EditableColumn
        :label="t('架构版本')"
        readonly
        :width="200">
        <EditableBlock :placeholder="t('输入集群后自动生成')">
          {{ item.cluster.cluster_type_name }}
        </EditableBlock>
      </EditableColumn>
      <CurrentVersionColumn
        v-model="item.current_versions"
        :cluster-id="item.cluster.id"
        :node-type="nodeType" />
      <TargetVersionColumn
        v-model="item.target_version"
        :cluster-id="item.cluster.id"
        :node-type="nodeType"
        :version-name="item.target_version_name" />
      <OperationColumn
        :create-row-method="createRowData"
        :table-data="tableData" />
    </EditableRow>
  </EditableTable>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';

  import RedisModel from '@services/model/redis/redis';
  import { type Redis } from '@services/model/ticket/ticket';
  import { getRedisList } from '@services/source/redis';

  import { useTicketDetail } from '@hooks';

  import { clusterRedisTypeList, ClusterTypes, TicketTypes } from '@common/const';

  import { type TabItem } from '@components/cluster-selector/Index.vue';
  import { withFixedParams } from '@components/selector-with-fixed-params';

  import BatchInput from '@views/db-manage/common/batch-input/Index.vue';
  import ClusterColumn from '@views/db-manage/redis/common/toolbox-field/cluster-column/Index.vue';

  import { random } from '@utils';

  import CurrentVersionColumn from '../common/CurrentVersionByClusterColumn.vue';
  import TargetVersionColumn from '../common/TargetVersionByClusterColumn.vue';

  interface Props {
    nodeType: string;
  }

  interface Exposes {
    getValue: () => Promise<
      {
        cluster_id: number;
        current_versions: string[];
        node_type: string;
        slave_current_versions: string[]; // 回显
        target_versions: {
          db_version_id: number;
          instance_role: string;
          ip: string;
          related_clusters: string[];
          slave_ip: string;
        }[];
      }[]
    >;
    resetTable: () => void;
  }

  interface IDataRow {
    cluster: {
      cluster_type: ClusterTypes;
      cluster_type_name: string;
      id: number;
      master_domain: string;
      proxy: RedisModel['proxy'];
    };
    current_versions: string[];
    target_version: number | undefined; // db_version_id
    target_version_name?: string; // 批量导入的版本名
  }

  const props = defineProps<Props>();

  const createRowData = (values = {} as Partial<IDataRow>): IDataRow => ({
    cluster: Object.assign(
      {
        cluster_type: '',
        cluster_type_name: '',
        id: 0,
        master_domain: '',
        proxy: [] as RedisModel['proxy'],
      },
      values.cluster,
    ),
    current_versions: values?.current_versions || ([] as string[]),
    target_version: values?.target_version,
    target_version_name: values?.target_version_name,
  });

  const { t } = useI18n();

  const editableTableRef = useTemplateRef('editableTable');

  useTicketDetail<Redis.VersionUpdateOnline>(TicketTypes.REDIS_VERSION_UPDATE_ONLINE, {
    onSuccess(ticketDetail) {
      const { details } = ticketDetail;
      const { clusters, infos, update_type: updateType } = details;

      // 用户切到「指定主机升级」后本组件也会挂载，另一种模式的 infos 不是集群维度，不能用来回填
      if (updateType !== 'cluster') {
        return;
      }

      tableData.value = infos.map((infoItem) => {
        // 新协议有 db_version_id，旧协议按 version 兜底，回填版本名由目标版本列映射成 id
        return createRowData({
          cluster: {
            master_domain: clusters[infoItem.cluster_id].immute_domain,
          } as IDataRow['cluster'],
          target_version: infoItem.target_versions[0].db_version_id,
          target_version_name:
            infoItem.target_version || infoItem.target_versions[0].version_name || infoItem.target_versions[0].version,
        });
      });
    },
  });

  const batchInputConfig = [
    {
      case: 'redis.test.1.db',
      key: 'master_domain',
      label: t('目标集群'),
    },
    {
      case: 'twemproxy-0.4.1-v36',
      key: 'version',
      label: t('目标版本'),
    },
  ];

  const tabListConfig = {
    [ClusterTypes.REDIS]: {
      getResourceList: withFixedParams(
        {
          cluster_type: clusterRedisTypeList,
        },
        (params: ServiceParameters<typeof getRedisList>) => getRedisList(params),
      ),
    },
  } as unknown as Record<ClusterTypes, TabItem>;

  const tableData = ref([createRowData()]);
  const tableKey = ref(random());

  const selected = computed(() => tableData.value.filter((item) => item.cluster.id).map((item) => item.cluster));

  const handleClusterBatchEdit = (list: RedisModel[]) => {
    const newList: IDataRow[] = [];
    list.forEach((item) => {
      newList.push(
        createRowData({
          cluster: {
            cluster_type: item.cluster_type,
            cluster_type_name: item.cluster_type_name,
            id: item.id,
            master_domain: item.master_domain,
            proxy: item.proxy,
          },
        }),
      );
    });
    // 追加模式：选择器只回传本次勾选，不按已有对象过滤（重复由主键列校验提示），丢弃主键为空的行
    tableData.value = [...tableData.value.filter((item) => item.cluster.master_domain), ...newList];
  };

  const handleBatchInput = (data: Record<string, any>[], isClear: boolean) => {
    const newList = data.reduce<IDataRow[]>((acc, item) => {
      acc.push(
        createRowData({
          cluster: {
            master_domain: item.master_domain,
          } as IDataRow['cluster'],
          target_version_name: item.version,
        }),
      );
      return acc;
    }, []);

    if (isClear) {
      tableKey.value = random();
      tableData.value = [...newList];
    } else {
      tableData.value = [...(selected.value.length ? tableData.value : []), ...newList];
    }
  };
  defineExpose<Exposes>({
    getValue: () =>
      editableTableRef.value!.validate().then(() => {
        return tableData.value.map((tableItem) => ({
          cluster_id: tableItem.cluster.id,
          current_versions: tableItem.current_versions,
          node_type: props.nodeType,
          slave_current_versions: [],
          target_versions: _.uniqBy(
            tableItem.cluster.proxy.map((proxyItem) => ({
              db_version_id: tableItem.target_version as number,
              instance_role: '',
              ip: proxyItem.ip,
              related_clusters: [],
              slave_ip: '',
            })),
            'ip',
          ),
        }));
      }),
    resetTable: () => {
      tableData.value = [createRowData()];
    },
  });
</script>
