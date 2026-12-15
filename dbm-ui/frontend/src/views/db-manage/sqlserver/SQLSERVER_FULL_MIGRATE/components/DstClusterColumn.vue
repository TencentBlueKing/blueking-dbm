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
  <EditableColumn
    :append-rules="rules"
    field="dstCluster"
    :label="t('目标集群')"
    :loading="loading"
    :min-width="350"
    required>
    <template #headAppend>
      <BatchEditColumn
        v-model="showBatchEdit"
        :placeholder="t('请输入集群域名,多个请用分隔符分隔')"
        :title="t('目标集群')"
        type="textarea"
        @change="handleBatchEditChange">
        <span
          v-bk-tooltips="t('统一设置：将该列统一设置为相同的值')"
          class="batch-edit-btn"
          @click="handleBatchEditShow">
          <DbIcon type="bulk-edit" />
        </span>
      </BatchEditColumn>
    </template>
    <EditableTextarea
      v-model="localValue"
      :placeholder="t('请输入集群域名,多个请用分隔符分隔')"
      @change="handleInputChange">
      <template #append>
        <DbIcon
          class="batch-host-select"
          type="batch-host-select"
          @click="handleBatchSelect" />
      </template>
    </EditableTextarea>
  </EditableColumn>
  <!-- 批量选择 -->
  <ClusterSelector
    v-model:is-show="showBatchSelector"
    :append-mode="false"
    :cluster-types="[ClusterTypes.SQLSERVER_HA, ClusterTypes.SQLSERVER_SINGLE]"
    :selected="selectedClusters"
    :tab-list-config="tabListConfig"
    @change="handleBatchSelectorChange" />
</template>
<script lang="ts" setup>
  import { useI18n } from 'vue-i18n';

  import SqlServerHaModel from '@services/model/sqlserver/sqlserver-ha';
  import SqlServerSingleModel from '@services/model/sqlserver/sqlserver-single';
  import { getHaClusterList } from '@services/source/sqlserveHaCluster';
  import { getSingleClusterList } from '@services/source/sqlserverSingleCluster';

  import { ClusterTypes } from '@common/const';
  import { batchSplitRegex, domainRegex } from '@common/regex';

  import ClusterSelector from '@components/cluster-selector/Index.vue';

  import BatchEditColumn from '@views/db-manage/common/batch-edit-column/Index.vue';

  interface Props {
    srcCluster: {
      cluster_type: ClusterTypes;
      id: number;
      major_version: string;
      master_domain: string;
    };
  }

  type Emits = (e: 'batch-edit', data: typeof modelValue.value, field: string) => void;

  const props = defineProps<Props>();

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<
    {
      cluster_type: ClusterTypes;
      id?: number;
      major_version: string;
      master_domain: string;
    }[]
  >({
    default: () => [],
  });

  const { t } = useI18n();
  const showBatchEdit = ref(false);

  const compareVersion = (dstVersion: string, srcVersion: string) => {
    const versionMatchReg = /[^\d]*(\d+)$/;
    const [, dstversionNum] = dstVersion.match(versionMatchReg) || ['', ''];
    const [, srcVersionNum] = srcVersion.match(versionMatchReg) || ['', ''];

    return srcVersionNum > dstversionNum;
  };

  const tabListConfig = {
    [ClusterTypes.SQLSERVER_HA]: {
      disabledRowConfig: [
        {
          handler: (data: SqlServerHaModel) => data.isOffline,
          tip: t('集群已禁用'),
        },
        {
          handler: (data: SqlServerHaModel) => compareVersion(data.major_version, props.srcCluster.major_version),
          tip: t('不允许高版本往低版本迁移'),
        },
      ],
      id: ClusterTypes.SQLSERVER_HA,
      multiple: true,
      name: t('SqlServer 主从'),
    },
    [ClusterTypes.SQLSERVER_SINGLE]: {
      disabledRowConfig: [
        {
          handler: (data: SqlServerSingleModel) => data.isOffline,
          tip: t('集群已禁用'),
        },
        {
          handler: (data: SqlServerSingleModel) => compareVersion(data.major_version, props.srcCluster!.major_version),
          tip: t('不允许高版本往低版本迁移'),
        },
      ],
      id: ClusterTypes.SQLSERVER_SINGLE,
      multiple: true,
      name: t('SqlServer 单节点'),
    },
  };

  const localValue = ref('');
  const loading = ref(false);
  const showBatchSelector = ref(false);
  const selectedClusters = computed<Record<string, SqlServerHaModel[]>>(() => ({
    [ClusterTypes.SQLSERVER_HA]: modelValue.value.filter(
      (item) => item.cluster_type === ClusterTypes.SQLSERVER_HA,
    ) as SqlServerHaModel[],
    [ClusterTypes.SQLSERVER_SINGLE]: modelValue.value.filter(
      (item) => item.cluster_type === ClusterTypes.SQLSERVER_SINGLE,
    ) as SqlServerHaModel[],
  }));

  const rules = [
    {
      message: t('集群域名格式不正确'),
      trigger: 'change',
      validator: () => {
        const invalidDomains = modelValue.value
          .filter((item) => !domainRegex.test(item.master_domain))
          .map((item) => item.master_domain);
        if (invalidDomains.length === 0) return true;
        return `${t('集群域名格式不正确')}: ${invalidDomains.join('、')}`;
      },
    },
    {
      message: t('不允许高版本往低版本迁移'),
      trigger: 'blur',
      validator: () => {
        if (!props.srcCluster.major_version) return true;
        const invalidDomains = modelValue.value
          .filter((item) => item.major_version && compareVersion(item.major_version, props.srcCluster.major_version))
          .map((item) => item.master_domain);
        if (invalidDomains.length === 0) return true;
        return `${t('不允许高版本往低版本迁移')}: ${invalidDomains.join('、')}`;
      },
    },
    {
      message: t('目标集群重复'),
      trigger: 'blur',
      validator: () => {
        const domains = modelValue.value.map((item) => item.master_domain);
        const duplicateDomains = domains.filter((domain, index) => domains.indexOf(domain) !== index);
        if (duplicateDomains.length === 0) return true;
        return `${t('目标集群重复')}: ${[...new Set(duplicateDomains)].join('、')}`;
      },
    },
    {
      message: t('目标集群不存在'),
      trigger: 'blur',
      validator: () => {
        const invalidDomains = modelValue.value.filter((item) => !item.id).map((item) => item.master_domain);
        if (invalidDomains.length === 0) return true;
        return `${t('目标集群不存在')}: ${invalidDomains.join('、')}`;
      },
    },
  ];

  const handleBatchEditShow = () => {
    showBatchEdit.value = true;
  };

  const handleBatchSelect = () => {
    showBatchSelector.value = true;
  };

  const fetchClusterData = async (domainStr: string): Promise<typeof modelValue.value> => {
    loading.value = true;
    const domains = domainStr.split(batchSplitRegex).filter(Boolean);
    return Promise.all([
      getHaClusterList({
        domain: domainStr,
        limit: -1,
      }),
      getSingleClusterList({
        domain: domainStr,
        limit: -1,
      }),
    ])
      .then((dataList) => {
        // 收集所有查询到的集群结果
        const allResults: typeof modelValue.value = [];
        dataList.forEach((data) => {
          if (data.count) {
            allResults.push(
              ...data.results.map((item) => ({
                cluster_type: item.cluster_type,
                id: item.id,
                major_version: item.major_version,
                master_domain: item.master_domain,
              })),
            );
          }
        });
        // 回填到原始域名列表：匹配到的填充完整信息，未匹配到的保留 id: undefined 以便校验规则捕获
        return domains.map((domain) => {
          const found = allResults.find((item) => item.master_domain === domain);
          return (
            found || {
              cluster_type: '' as ClusterTypes,
              id: undefined,
              major_version: '',
              master_domain: domain,
            }
          );
        });
      })
      .finally(() => {
        loading.value = false;
      });
  };

  // 请求序号：输入被清空或再次输入时，早先的响应不能再回写 modelValue 与 loading
  let fetchSeq = 0;

  const handleInputChange = (value: string) => {
    // 输入被删空时必须同步清空提交字段，否则 localValue 显示为空而 modelValue 仍留着旧集群
    if (!value) {
      fetchSeq += 1;
      modelValue.value = [];
      return;
    }
    const currentSeq = ++fetchSeq;
    const domainStr = value.split(batchSplitRegex).join(',');
    fetchClusterData(domainStr).then((temp) => {
      if (currentSeq === fetchSeq) {
        modelValue.value = temp;
      }
    });
  };

  const handleBatchEditChange = (value: string | string[]) => {
    // 将输入值转换为域名字符串
    const domains = Array.isArray(value) ? value : value.split(batchSplitRegex);
    const domainStr = domains.join(',');
    // 获取集群数据
    fetchClusterData(domainStr).then((temp) => {
      modelValue.value = temp;
      localValue.value = temp.map((item) => item.master_domain).join('\n');
      // 触发批量编辑事件
      emits('batch-edit', temp, 'dstCluster');
    });
  };

  const handleBatchSelectorChange = (selected: Record<string, SqlServerHaModel[]>) => {
    const data = [...selected[ClusterTypes.SQLSERVER_HA], ...selected[ClusterTypes.SQLSERVER_SINGLE]];
    modelValue.value = data.map((item) => ({
      cluster_type: item.cluster_type,
      id: item.id,
      major_version: item.major_version,
      master_domain: item.master_domain,
    }));
    localValue.value = data.map((item) => item.master_domain).join('\n');
  };

  const fetchCluster = async (domains: string[]) => {
    if (domains.length === 0) return;
    const domainStr = domains.join(',');
    const temp = await fetchClusterData(domainStr);
    modelValue.value = temp;
    localValue.value = temp.map((item) => item.master_domain).join('\n');
    return temp;
  };

  defineExpose({
    fetchCluster,
  });
</script>
<style lang="less" scoped>
  .batch-edit-btn {
    font-size: 14px;
    color: #3a84ff;
    cursor: pointer;
  }

  .batch-host-select {
    font-size: 14px;
    cursor: pointer;

    &:hover {
      color: #3a84ff;
    }
  }
</style>
