/*
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at https://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for
 * the specific language governing permissions and limitations under the License.
 */

import { InfoBox, Input } from 'bkui-vue';
import { h, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { RouterLink } from 'vue-router';

import { getList as getOpenareaTemplateList } from '@services/source/openarea';

import { useCreateTicket } from '@hooks';

import { ClusterTypes, TicketTypes } from '@common/const';

interface ClusterCommon {
  cluster_alias: string;
  cluster_name: string;
  cluster_type: string;
  id: number;
  master_domain?: string;
  phase: string;
}

export const useOperateClusterBasic = (clusterType: ClusterTypes, options: { onSuccess: () => void }) => {
  const { t } = useI18n();
  const { run: createTicketRun } = useCreateTicket<{ cluster_id?: number; cluster_ids?: number[] }>(undefined, {
    isToolbox: false,
    onSuccess: () => options.onSuccess(),
    successMessage: t('操作提交成功'),
  });

  // 单个禁用 / 删除弹窗的备注，每次打开时重置
  const operateRemark = ref('');

  const renderRemarkInput = () => (
    <div class='mt-16'>
      <div style='margin-bottom: 8px; font-size: 14px; line-height: 20px; color: #313238'>{t('备注')}</div>
      {h(Input, {
        maxlength: 500,
        modelValue: operateRemark.value,
        'onUpdate:modelValue': (value: string | number) => {
          operateRemark.value = String(value ?? '');
        },
        placeholder: t('请输入备注'),
        rows: 4,
        showWordLimit: true,
        type: 'textarea',
      })}
    </div>
  );

  // 除 大数据 、redis集群、k8s 暂未支持，其余都已支持批量提单
  const batchOperateTicketTypeList: string[] = [
    TicketTypes.MYSQL_SINGLE_DISABLE,
    TicketTypes.MYSQL_SINGLE_ENABLE,
    TicketTypes.MYSQL_SINGLE_DESTROY,
    TicketTypes.MYSQL_HA_DISABLE,
    TicketTypes.MYSQL_HA_ENABLE,
    TicketTypes.MYSQL_HA_DESTROY,
    TicketTypes.TENDBCLUSTER_DISABLE,
    TicketTypes.TENDBCLUSTER_ENABLE,
    TicketTypes.TENDBCLUSTER_DESTROY,
    TicketTypes.REDIS_INSTANCE_OPEN,
    TicketTypes.REDIS_INSTANCE_CLOSE,
    TicketTypes.REDIS_INSTANCE_DESTROY,
    TicketTypes.MONGODB_DISABLE,
    TicketTypes.MONGODB_ENABLE,
    TicketTypes.MONGODB_DESTROY,
    TicketTypes.SQLSERVER_DISABLE,
    TicketTypes.SQLSERVER_ENABLE,
    TicketTypes.SQLSERVER_DESTROY,
  ];

  const getDetailParam = (ticketType: TicketTypes, dataList: { id: number }[]) => {
    const idList = dataList.map((item) => item.id);
    if (batchOperateTicketTypeList.includes(ticketType as string)) {
      return {
        cluster_ids: idList,
      };
    }
    return {
      cluster_id: idList[0],
    };
  };

  const ticketTypeMap: Record<
    string,
    {
      delete: TicketTypes;
      disable: TicketTypes;
      enable: TicketTypes;
    }
  > = {
    [ClusterTypes.DORIS]: {
      delete: TicketTypes.DORIS_DESTROY,
      disable: TicketTypes.DORIS_DISABLE,
      enable: TicketTypes.DORIS_ENABLE,
    },
    [ClusterTypes.ES]: {
      delete: TicketTypes.ES_DESTROY,
      disable: TicketTypes.ES_DISABLE,
      enable: TicketTypes.ES_ENABLE,
    },
    [ClusterTypes.HDFS]: {
      delete: TicketTypes.HDFS_DESTROY,
      disable: TicketTypes.HDFS_DISABLE,
      enable: TicketTypes.HDFS_ENABLE,
    },
    [ClusterTypes.K8S_QDRANT_HA]: {
      delete: TicketTypes.K8S_QDRANT_DELETE,
      disable: TicketTypes.K8S_QDRANT_DISABLE,
      enable: TicketTypes.K8S_QDRANT_ENABLE,
    },
    [ClusterTypes.K8S_SURREALDB]: {
      delete: TicketTypes.K8S_SURREALDB_DELETE,
      disable: TicketTypes.K8S_SURREALDB_DISABLE,
      enable: TicketTypes.K8S_SURREALDB_ENABLE,
    },
    [ClusterTypes.K8S_VICTORIAMETRICS]: {
      delete: TicketTypes.K8S_VICTORIAMETRICS_DESTROY,
      disable: TicketTypes.K8S_VICTORIAMETRICS_DISABLE,
      enable: TicketTypes.K8S_VICTORIAMETRICS_ENABLE,
    },
    [ClusterTypes.KAFKA]: {
      delete: TicketTypes.KAFKA_DESTROY,
      disable: TicketTypes.KAFKA_DISABLE,
      enable: TicketTypes.KAFKA_ENABLE,
    },
    [ClusterTypes.MONGODB]: {
      delete: TicketTypes.MONGODB_DESTROY,
      disable: TicketTypes.MONGODB_DISABLE,
      enable: TicketTypes.MONGODB_ENABLE,
    },
    [ClusterTypes.PULSAR]: {
      delete: TicketTypes.PULSAR_DESTROY,
      disable: TicketTypes.PULSAR_DISABLE,
      enable: TicketTypes.PULSAR_ENABLE,
    },
    [ClusterTypes.REDIS]: {
      delete: TicketTypes.REDIS_DESTROY,
      disable: TicketTypes.REDIS_PROXY_CLOSE,
      enable: TicketTypes.REDIS_PROXY_OPEN,
    },
    [ClusterTypes.REDIS_INSTANCE]: {
      delete: TicketTypes.REDIS_INSTANCE_DESTROY,
      disable: TicketTypes.REDIS_INSTANCE_CLOSE,
      enable: TicketTypes.REDIS_INSTANCE_OPEN,
    },
    [ClusterTypes.RIAK]: {
      delete: TicketTypes.RIAK_CLUSTER_DESTROY,
      disable: TicketTypes.RIAK_CLUSTER_DISABLE,
      enable: TicketTypes.RIAK_CLUSTER_ENABLE,
    },
    [ClusterTypes.SQLSERVER]: {
      delete: TicketTypes.SQLSERVER_DESTROY,
      disable: TicketTypes.SQLSERVER_DISABLE,
      enable: TicketTypes.SQLSERVER_ENABLE,
    },
    [ClusterTypes.TENDBCLUSTER]: {
      delete: TicketTypes.TENDBCLUSTER_DESTROY,
      disable: TicketTypes.TENDBCLUSTER_DISABLE,
      enable: TicketTypes.TENDBCLUSTER_ENABLE,
    },
    [ClusterTypes.TENDBHA]: {
      delete: TicketTypes.MYSQL_HA_DESTROY,
      disable: TicketTypes.MYSQL_HA_DISABLE,
      enable: TicketTypes.MYSQL_HA_ENABLE,
    },
    [ClusterTypes.TENDBSINGLE]: {
      delete: TicketTypes.MYSQL_SINGLE_DESTROY,
      disable: TicketTypes.MYSQL_SINGLE_DISABLE,
      enable: TicketTypes.MYSQL_SINGLE_ENABLE,
    },
  };

  const ticketTypeInfo = ticketTypeMap[clusterType];

  // K8s 集群没有传统域名，仍展示集群名；传统集群展示主域名
  const isK8sCluster = clusterType.includes('k8s');
  const getClusterDisplayName = (item: ClusterCommon) =>
    isK8sCluster ? item.cluster_name : item.master_domain || item.cluster_name;

  const handleConfirm = (ticketType: TicketTypes, dataList: { id: number }[], remark = '') =>
    createTicketRun({
      details: getDetailParam(ticketType, dataList),
      remark,
      ticket_type: ticketType,
    });

  const submitWithRemark = async (ticketType: TicketTypes, dataList: { id: number }[]) => {
    const ticketId = await handleConfirm(ticketType, dataList, operateRemark.value);
    return Boolean(ticketId);
  };

  const handleDisableCluster = <T extends ClusterCommon>(dataList: T[]) => {
    operateRemark.value = '';
    const subTitle = () => (
      <>
        <div style='background-color: #F5F7FA; padding: 8px 16px;'>
          <div>
            {t('集群')} :
            <span
              class='ml-8'
              style='color: #313238'>
              {dataList.map(getClusterDisplayName).join('，')}
            </span>
          </div>
          <div class='mt-4'>{t('被禁用后将无法访问，如需恢复访问，可以再次「启用」')}</div>
        </div>
        {renderRemarkInput()}
      </>
    );
    const instance = InfoBox({
      cancelText: t('取消'),
      confirmText: t('禁用'),
      contentAlign: 'left',
      footerAlign: 'center',
      headerAlign: 'center',
      infoType: 'warning',
      onConfirm: async () => {
        if (!(await submitWithRemark(ticketTypeInfo.disable, dataList))) {
          setTimeout(() => instance.show(), 0);
        }
      },
      subTitle,
      theme: 'danger',
      title: t('确定禁用集群？'),
    });
  };

  const handleEnableCluster = <T extends ClusterCommon>(dataList: T[]) => {
    const subTitle = (
      <div style='background-color: #F5F7FA; padding: 8px 16px;'>
        <div>
          {t('集群')} :
          <span
            class='ml-8'
            style='color: #313238'>
            {dataList.map(getClusterDisplayName).join('，')}
          </span>
        </div>
        <div class='mt-4'>{t('启用后，将会恢复访问')}</div>
      </div>
    );
    InfoBox({
      cancelText: t('取消'),
      confirmText: t('启用'),
      contentAlign: 'left',
      footerAlign: 'center',
      headerAlign: 'center',
      onConfirm: () => {
        handleConfirm(ticketTypeInfo.enable, dataList);
      },
      subTitle,
      title: t('确定启用集群？'),
    });
  };

  const handleDeleteCluster = async <T extends ClusterCommon>(dataList: T[]) => {
    operateRemark.value = '';
    const clusterDisplayNames = dataList.map(getClusterDisplayName).join('，');
    const clusterIds = new Set(dataList.map((item) => item.id));
    const clusterDomains = new Set(dataList.map((item) => item.master_domain).filter(Boolean));

    let relatedTemplateNames: string[] = [];
    try {
      const { results } = await getOpenareaTemplateList({ limit: -1, offset: 0 });
      relatedTemplateNames = results
        .filter(
          (item) =>
            clusterIds.has(item.source_cluster_id) ||
            Boolean(item.source_cluster.id && clusterIds.has(item.source_cluster.id)) ||
            Boolean(item.source_cluster_snapshot.id && clusterIds.has(item.source_cluster_snapshot.id)) ||
            Boolean(item.source_cluster.immute_domain && clusterDomains.has(item.source_cluster.immute_domain)) ||
            Boolean(
              item.source_cluster_snapshot.immute_domain &&
                clusterDomains.has(item.source_cluster_snapshot.immute_domain),
            ),
        )
        .map((item) => item.config_name);
    } catch {
      relatedTemplateNames = [];
    }

    const templateRouteName =
      clusterType === ClusterTypes.TENDBCLUSTER ? TicketTypes.TENDBCLUSTER_OPEN_AREA : TicketTypes.MYSQL_OPEN_AREA;
    const subTitle = () => {
      const templateCount = relatedTemplateNames.length;
      const templateNames =
        templateCount > 5
          ? `${relatedTemplateNames.slice(0, 5).join('、')}${t('等n个', [templateCount - 5])}`
          : relatedTemplateNames.join('、');
      return (
        <>
          <div style='background-color: #F5F7FA; padding: 8px 16px;'>
            <div>
              {t('集群')} :
              <span
                class='ml-8'
                style='color: #313238'>
                {clusterDisplayNames}
              </span>
            </div>
            <div class='mt-4'>{t('删除后将产生以下影响')}：</div>
            <div class='mt-4'>1. {t('删除xxx集群', [clusterDisplayNames])}</div>
            <div class='mt-4'>2. {t('删除xxx实例数据，停止相关进程', [clusterDisplayNames])}</div>
            <div class='mt-4'>3. {t('回收主机')}</div>
            {templateCount > 0 && (
              <div class='mt-4'>
                4.{' '}
                {t('该集群被n个开区模板引用（名称列表），删除后需更换源集群才能继续开区', [
                  templateCount,
                  templateNames,
                ])}
                <RouterLink
                  class='ml-8'
                  to={{ name: templateRouteName }}>
                  {t('去查看')}
                </RouterLink>
              </div>
            )}
          </div>
          {renderRemarkInput()}
        </>
      );
    };
    const instance = InfoBox({
      cancelText: t('取消'),
      confirmText: t('删除'),
      contentAlign: 'left',
      footerAlign: 'center',
      headerAlign: 'center',
      infoType: 'warning',
      onConfirm: async () => {
        if (!(await submitWithRemark(ticketTypeInfo.delete, dataList))) {
          setTimeout(() => instance.show(), 0);
        }
      },
      subTitle,
      theme: 'danger',
      title: t('确定删除集群？'),
    });
  };

  return {
    handleDeleteCluster,
    handleDisableCluster,
    handleEnableCluster,
  };
};
