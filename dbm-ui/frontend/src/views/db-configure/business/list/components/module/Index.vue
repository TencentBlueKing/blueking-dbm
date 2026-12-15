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
  <div class="module-content">
    <BkLoading
      :loading="loading"
      style="height: 100%"
      :z-index="12">
      <!-- 模块头部信息 -->
      <DbCard
        class="module-header-card mb-16"
        :class="{ 'has-version-panel': [DBTypes.MYSQL, DBTypes.TENDBCLUSTER].includes(dbType) }"
        mode="collapse"
        :title="treeNode?.name">
        <template #desc>
          <div class="module-header-actions">
            <DbTag theme="info">
              {{ t('模块配置') }}
            </DbTag>
            <AuthTemplate
              action-id="dbconfig_edit"
              class="module-header-actions"
              :resource="dbType">
              <BkButton
                size="small"
                theme="primary"
                @click="handleCloneModule">
                {{ t('克隆') }}
              </BkButton>
              <BkPopConfirm
                :cancel-text="t('取消')"
                :confirm-config="{ theme: 'danger' } as any"
                :confirm-text="t('确认删除')"
                :disabled="moduleInfo.relatedClusterCount > 0"
                :title="t('确认删除？')"
                trigger="click"
                :width="275"
                @confirm="handleDeleteModule">
                <template #content>
                  <div
                    class="mb-16"
                    style="line-height: 20px">
                    <p class="mb-6">
                      {{ t('模块名称_:_name', { name: moduleInfo.moduleName }) }}
                    </p>
                    <p>
                      {{ t('删除后无法恢复，请谨慎修改！') }}
                    </p>
                  </div>
                </template>
                <span @click.stop>
                  <BkButton
                    v-bk-tooltips="{
                      content: t('关联集群不为空，不能删除'),
                      disabled: moduleInfo.relatedClusterCount <= 0,
                    }"
                    :disabled="moduleInfo.relatedClusterCount > 0"
                    size="small">
                    {{ t('删除') }}
                  </BkButton>
                </span>
              </BkPopConfirm>
            </AuthTemplate>
          </div>
        </template>
        <Component
          :is="moduleInfoComponent[dbType]"
          ref="moduleInfoRef"
          :cluster-type="clusterType"
          :module-info="moduleInfo" />
        <!-- 按层展示版本与 OS；创建后仅 OS 可改 -->
        <ModuleVersionPanel
          :cluster-type="clusterType"
          :db-type="dbType"
          :db-version-info="dbVersionInfo"
          :module-id="moduleInfo.moduleId"
          @updated="handleVersionInfoUpdated" />
      </DbCard>

      <ConfTab
        class="module-conf-tab"
        :db-module-id="moduleInfo.moduleId"
        show-operation-record-tab>
        <template #default="{ tab, namespace }">
          <BkAlert
            class="mb-16"
            closable
            theme="info">
            {{ t('参数值默认继承自') }}
            <a
              class="alert-link"
              @click="openBusinessConfig(tab)">
              {{ t('业务配置') }}
            </a>
            {{
              t(
                ' ；业务配置更新时，未自定义的参数值会自动同步。修改后将转为「自定义」，不再随业务配置更新。可通过「恢复默认」重新继承业务配置。',
              )
            }}
          </BkAlert>
          <OperationRecord
            v-if="tab.conf_type === 'operationRecord'"
            level-name="module"
            :level-value="moduleInfo.moduleId"
            :namespace="namespace" />
          <ParamTable
            v-else
            :conf-type="tab.conf_type"
            fixed-pagination
            level-name="module"
            :level-value="moduleInfo.moduleId"
            :namespace="tab.namespace"
            selectable
            sticky-operations
            :version="tab.conf_file" />
        </template>
      </ConfTab>
    </BkLoading>
  </div>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';
  import { useRoute, useRouter } from 'vue-router';

  import type { ComponentVersionInfo } from '@services/source/cmdb';
  import { getModules } from '@services/source/cmdb';
  import type { ParameterConfigItem } from '@services/source/configs';
  import { deleteModuleConfig, getLevelConfig } from '@services/source/configs';

  import { clusterTypeInfos, ClusterTypes, DBTypes } from '@common/const';

  import type { ModuleInfo, TreeData } from '@views/db-configure/common/types';
  import ConfTab from '@views/db-configure/components/ConfTab.vue';
  import ParamTable from '@views/db-configure/components/ParamTable.vue';

  import { messageSuccess } from '@utils';

  import OperationRecord from '../OperationRecord.vue';

  import MySql from './com-factory/MySql.vue';
  import SqlServer from './com-factory/SqlServer.vue';
  import TendbCluster from './com-factory/TendbCluster.vue';
  import ModuleVersionPanel from './components/ModuleVersionPanel.vue';

  /** 子组件暴露的方法接口 */
  interface ModuleInfoComponentExposes {
    getResetValues: () => Partial<ModuleInfo>;
    parseConfig: (confItems: ParameterConfigItem[]) => Partial<ModuleInfo>;
  }

  /** 动态组件 ref */
  const moduleInfoRef = ref<ModuleInfoComponentExposes | null>(null);

  const route = useRoute();
  const router = useRouter();
  const { t } = useI18n();

  /** 新开 tab 打开业务配置详情页（DbConfigureDetail） */
  const openBusinessConfig = (tab: { conf_file: string; conf_type: string }) => {
    const href = router.resolve({
      name: 'DbConfigureDetail',
      params: {
        clusterType: clusterType.value,
        confType: tab.conf_type,
        version: tab.conf_file,
      },
    }).href;
    window.open(href, '_blank');
  };

  const treeNode = inject<ComputedRef<TreeData>>('treeNode');

  const clusterType = computed(() => (route.params.clusterType as ClusterTypes) || ClusterTypes.TENDBSINGLE);
  const dbType = computed(() => clusterTypeInfos[clusterType.value]?.dbType || DBTypes.MYSQL);

  const moduleInfo: ModuleInfo = reactive({
    bufferPercent: '', // 内存分片比率 (SqlServer)
    charset: '',
    maxRemainMemGb: '', // 最大OS保留内存 (SqlServer)
    moduleId: 0,
    moduleName: '',
    relatedClusterCount: 0,
    relatedClusterList: [], // 关联集群列表（包含 ID 和名称）
    relatedClusters: '',
    spiderVersion: '', // 接入层版本 (TenDBCluster)
    syncType: '', // 主从方式 (SqlServer)
    systemVersion: '', // 操作系统版本 (SqlServer)
    updatedAt: '',
    updatedBy: '',
    version: '', // 数据库版本
  });

  /** 根据 dbType 渲染对应的模块信息组件 */
  const moduleInfoComponent = {
    [DBTypes.MYSQL]: MySql,
    [DBTypes.SQLSERVER]: SqlServer,
    [DBTypes.TENDBCLUSTER]: TendbCluster,
  } as Record<DBTypes, any>;

  // ============ 版本约束展示（协议第 3 节：模块列表新增 db_version_info） ============
  /** 各组件版本展示信息；存量模块未设置时为 {}，前端兼容空对象 */
  const dbVersionInfo = ref<Record<string, ComponentVersionInfo>>({});

  /** 拉取模块列表以获取 db_version_info（当前选中模块） */
  const { run: fetchModuleVersionInfo } = useRequest(getModules, {
    manual: true,
    onSuccess(result) {
      const matched = result.find((item) => item.db_module_id === moduleInfo.moduleId);
      dbVersionInfo.value = matched?.db_version_info ?? {};
    },
  });

  /** OS 编辑成功后更新展示数据 */
  const handleVersionInfoUpdated = (value: Record<string, ComponentVersionInfo>) => {
    dbVersionInfo.value = value;
  };

  /** 获取模块部署信息 */
  const { loading, run: fetchModuleConfig } = useRequest(getLevelConfig, {
    manual: true,
    onSuccess(result) {
      // 通过 ref 调用子组件的 parseConfig 方法并获取返回值
      const updates = moduleInfoRef.value?.parseConfig(result.conf_items) || {};
      Object.assign(moduleInfo, updates);

      moduleInfo.updatedBy = result.updated_by || '';
      moduleInfo.updatedAt = result.updated_at || '';
    },
  });

  /** 构建关联集群信息 */
  const buildRelatedClusters = () => {
    if (!treeNode?.value) return;

    // 模块节点的关联集群存放在独立字段 clusters，避免污染 BkTree 的渲染数据
    const clusterNodes = treeNode.value.clusters || [];

    if (clusterNodes.length > 0) {
      moduleInfo.relatedClusterCount = clusterNodes.length;
      moduleInfo.relatedClusterList = clusterNodes.map((node) => ({
        id: node.id,
        name: node.name,
      }));
      moduleInfo.relatedClusters = clusterNodes.map((node) => node.name).join(', ');
    } else {
      moduleInfo.relatedClusterCount = 0;
      moduleInfo.relatedClusterList = [];
      moduleInfo.relatedClusters = '';
    }
  };

  // 监听节点 treeId 而不是 inject 来的 ComputedRef 本身：后者 old 与 node 是同一个 ref 对象，treeId 比较恒等，切换节点后不会再触发
  watch(
    () => treeNode?.value?.treeId,
    (treeId) => {
      const node = treeNode?.value;
      if (treeId && node) {
        // 通过 ref 调用子组件的 getResetValues 方法并重置模块信息（首次执行时子组件未挂载，moduleInfo 本就是初始值）
        const resetValues = moduleInfoRef.value?.getResetValues() || {};
        Object.assign(moduleInfo, resetValues);

        moduleInfo.moduleId = node.id;
        moduleInfo.moduleName = node.name;

        buildRelatedClusters();

        if (Object.keys(moduleInfoComponent).includes(dbType.value)) {
          fetchModuleConfig({
            bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
            conf_type: 'deploy',
            level_name: 'module',
            level_value: node.id,
            meta_cluster_type: clusterType.value,
            version: 'deploy_info',
          });

          // 拉取模块版本约束信息（MySQL 系列纳入版本约束的类型）
          if ([ClusterTypes.TENDBCLUSTER, ClusterTypes.TENDBHA, ClusterTypes.TENDBSINGLE].includes(clusterType.value)) {
            fetchModuleVersionInfo({
              bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
              cluster_type: clusterType.value,
            });
          }
        }
      }
    },
    { immediate: true },
  );

  /**
   * 克隆模块
   * 只需路由跳转，不调用 useTreeData：该 hook 会额外请求一次拓扑树、provide treeNode 并注册路由同步 watch
   */
  const handleCloneModule = () => {
    router.push({
      name: 'DbConfigureCloneModule',
      params: {
        clusterType: clusterType.value,
      },
      query: {
        charset: moduleInfo.charset,
        confFile: moduleInfo.version,
        moduleId: moduleInfo.moduleId,
        moduleName: moduleInfo.moduleName,
      },
    });
  };

  const refreshTree = inject<() => void>('refreshTree');

  /** 删除模块 */
  const { run: runDeleteModule } = useRequest(deleteModuleConfig, {
    manual: true,
    onSuccess() {
      messageSuccess(t('删除成功'));
      refreshTree?.();
    },
  });

  const handleDeleteModule = () => {
    runDeleteModule({
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      db_module_id: moduleInfo.moduleId,
      meta_cluster_type: clusterType.value,
    });
  };
</script>

<style lang="less" scoped>
  .module-content {
    height: 100%;
  }

  .module-header-card {
    :deep(.db-card-content) {
      padding: 0;
    }

    &.has-version-panel {
      padding: 12px 0 0;

      :deep(.db-card-header) {
        min-height: 32px;
        padding: 0 24px;
      }

      :deep(.module-info-bar) {
        min-height: 40px;
        padding: 0 24px;
        box-sizing: border-box;
      }
    }
  }

  .module-header-actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }

  .module-conf-tab {
    --param-operations-sticky-top: 42px;

    :deep(.bk-tab-header) {
      position: sticky;
      top: 0;
      z-index: 99;
      background: #f0f1f5;
    }

    box-shadow: 0 2px 4px 0 rgb(25 25 41 / 5%);

    :deep(.bk-tab-content) {
      padding: 16px 16px 0;
      background: #fff;
    }
  }

  .module-operation-record {
    padding-top: 16px;
    margin-top: 16px;
    background: #fff;
    box-shadow: 0 2px 4px 0 rgb(25 25 41 / 5%);
  }
</style>

<style lang="less">
  .alert-link {
    color: #3a84ff;
    cursor: pointer;

    &:hover {
      color: #699df4;
    }
  }
</style>
