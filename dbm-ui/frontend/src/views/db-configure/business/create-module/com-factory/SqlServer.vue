<!--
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
-->

<template>
  <SmartAction>
    <BkAlert
      class="mb-16"
      closable
      theme="info"
      :title="
        t(
          '模块是配置管理单元_用于组织一组使用相同数据库配置_版本_字符集_部署规格等_的集群_新建模块的参数默认继承业务级当前值_',
        )
      " />
    <DbForm
      ref="formRef"
      class="create-module-page"
      :label-width="100"
      :model="formData"
      :rules="rules"
      :scroll-align-to-top="false">
      <!-- 模块信息 & 部署规格（紧凑布局） -->
      <div class="module-info-card">
        <FormItemWithHint
          class="form-item-name"
          :label="t('模块名称')"
          :model="formData.alias_name"
          property="alias_name"
          required
          :rules="rules.alias_name">
          <template #hint>
            {{ t('仅支持小写字母、数字、连字符，同时会参与集群域名生成，') }}
            <span class="hint-warning"> {{ t('创建后不可改') }}</span>
          </template>
          <div class="module-name-row">
            <DbInput
              v-model.trim="formData.alias_name"
              class="module-name-input"
              :maxlength="63"
              :placeholder="t('请输入模块名')"
              show-word-limit
              @change="handleValidate" />
            <DomainPreview :module-name="formData.alias_name" />
          </div>
        </FormItemWithHint>
        <!-- 数据库信息 -->
        <BkFormItem
          :label="t('数据库信息')"
          required>
          <div class="db-config-row">
            <FormItemWithHint
              class="custom-form-item version-select-inline"
              property="version"
              required
              :show-label="false">
              <DbVersionSelect
                v-model="formData.version"
                :db-type="DBTypes.SQLSERVER"
                @change="handleValidate" />
            </FormItemWithHint>
            <DbInput
              class="ha-mode-input"
              disabled
              :model-value="haModeDisplay"
              :prefix="t('主从方式')" />
            <FormItemWithHint
              class="custom-form-item charset-select-inline"
              property="character_set"
              required
              :show-label="false">
              <DbSelect
                v-model="formData.character_set"
                :clearable="false"
                filterable
                :placeholder="t('请选择')"
                :prefix="t('字符集')"
                @change="handleValidate">
                <DbOption
                  v-for="(item, index) of characterSets"
                  :key="index"
                  :label="item"
                  :value="item" />
              </DbSelect>
            </FormItemWithHint>
          </div>
        </BkFormItem>
        <!-- 部署规格 -->
        <BkFormItem
          :label="t('部署规格')"
          required>
          <div class="db-config-row">
            <FormItemWithHint
              class="custom-form-item os-version-select-inline"
              property="operatingSystemVersion"
              required
              :show-label="false">
              <DbSelect
                v-model="formData.operatingSystemVersion"
                filterable
                multiple
                :placeholder="t('请选择（可多选）')"
                :prefix="t('操作系统版本')">
                <DbOption
                  v-for="item in operatingSystemVersionList"
                  :key="item"
                  :label="item"
                  :value="item" />
              </DbSelect>
            </FormItemWithHint>
            <FormItemWithHint
              class="custom-form-item memory-allocation-ratio-input"
              property="memoryAllocationRatio"
              required
              :show-label="false">
              <DbInput
                v-model="formData.memoryAllocationRatio"
                :allow-empty-value="false"
                :max="80"
                :min="50"
                :prefix="t('内存分配比率')"
                suffix="%"
                type="number" />
            </FormItemWithHint>
            <FormItemWithHint
              class="custom-form-item reserved-memory-input"
              property="maxSystemReservedMemory"
              required
              :show-label="false">
              <DbInput
                v-model="formData.maxSystemReservedMemory"
                :allow-empty-value="false"
                disabled
                :min="1"
                :prefix="t('最大 OS 保留内存')"
                suffix="GB"
                type="number" />
            </FormItemWithHint>
          </div>
        </BkFormItem>
      </div>

      <!-- 参数配置 — 四个 Tab -->
      <div class="param-config-wrapper mt-16">
        <BkTab
          :key="tabRenderKey"
          v-model:active="activeConfType"
          type="card-tab">
          <BkTabPanel
            v-for="tab of confTabs"
            :key="tab.conf_file"
            :name="tab.conf_file"
            render-directive="show">
            <template #label>
              {{ tab.name }}
              <span
                v-if="(tabChangedCountMap[tab.conf_file] ?? 0) > 0"
                class="tab-modified-dot" />
            </template>
            <ParamTable
              :ref="(el: any) => setTableRef(tab.name, el)"
              :conf-type="tab.conf_type"
              :namespace="tab.namespace"
              :version="tab.conf_file" />
          </BkTabPanel>
        </BkTab>
      </div>
    </DbForm>
    <template #action>
      <BkButton
        class="w-88"
        :loading="isSubmitting"
        theme="primary"
        @click="handleSubmit">
        {{ t('确定') }}
      </BkButton>
      <DbResetButton
        class="ml-8"
        :confirm-handler="handleReset"
        :disabled="isSubmitting" />
      <BkButton
        class="w-88 ml-8"
        :disabled="isSubmitting"
        @click="handleCancel">
        {{ t('取消') }}
      </BkButton>
      <template v-if="totalChangedCount > 0">
        <I18nT
          class="total-change-stats"
          keypath="总计已修改n项"
          tag="span">
          <template #n>
            <span class="change-count">{{ totalChangedCount }}</span>
          </template>
        </I18nT>
        <span class="stats-tips">{{ t('提交后将固化为【自定义】，不再随业务变化') }}</span>
      </template>
    </template>
  </SmartAction>
  <Teleport to="#dbContentTitleAppend">
    <span class="create-module-nav">
      <DbTag theme="info">
        {{ clusterTypeInfos[clusterType]?.name || clusterType }}
      </DbTag>
      <span class="create-module-nav-desc"> {{ t('业务') }} : {{ bizInfo.name }} </span>
    </span>
  </Teleport>
</template>

<script setup lang="ts">
  import { I18nT, useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { checkDbModuleUnique, createModules } from '@services/source/cmdb';
  import { getListClusterModuleConfFiles, saveModulesDeployInfo } from '@services/source/configs';
  import { listSqlserverSystemVersion } from '@services/source/version';

  import { useGlobalBizs } from '@stores';

  import { clusterTypeInfos, ClusterTypes, DBTypes } from '@common/const';

  import FormItemWithHint from '@components/form-item-with-hint/Index.vue';

  import DomainPreview from '@views/db-configure/components/DomainPreview.vue';
  import { saveConfigureState } from '@views/db-configure/utils/configureState';

  import { messageError, random } from '@utils';

  import DbVersionSelect from '../components/DbVersionSelect.vue';
  import ParamTable from '../components/ParamTable.vue';

  type Emits = (e: 'routerBack') => void;

  const emits = defineEmits<Emits>();

  const { t } = useI18n();
  const router = useRouter();
  const route = useRoute();
  const globalBizsStore = useGlobalBizs();

  const clusterType = ref(route.params.clusterType as ClusterTypes);
  const bizId = window.PROJECT_CONFIG.BIZ_ID;

  // 业务信息
  const bizInfo = computed(() => globalBizsStore.bizs.find((info) => info.bk_biz_id === bizId) || { name: '' });

  const isSubmitting = ref(false);

  const characterSets = ['Chinese_PRC_CI_AS', 'Latin1_General_100_CI_AS'];

  /** 触发表单校验（版本或字符集 change 时） */
  const handleValidate = () => {
    formRef.value?.validate();
  };

  // 表单数据
  const getFormData = () => ({
    alias_name: '',
    character_set: 'Chinese_PRC_CI_AS',
    haMode: 'mirroring',
    maxSystemReservedMemory: 32,
    memoryAllocationRatio: 80,
    operatingSystemVersion: [] as string[],
    version: '',
  });
  const formData = reactive(getFormData());
  const formRef = ref();

  const haModeDisplay = computed(() => (formData.haMode === 'mirroring' ? t('镜像') : 'always on'));

  const rules = {
    alias_name: [
      {
        message: t('格式不正确_请勿使用中文_大写字母_空格_下划线或特殊符号'),
        trigger: 'blur',
        validator: (value: string) => {
          if (/^[a-z0-9-]+$/.test(value)) {
            return true;
          }
          return false;
        },
      },
      {
        message: t('不能以连字符开头或结尾'),
        trigger: 'blur',
        validator: (value: string) => {
          if (/^(?!-).*(?<!-)$/.test(value)) {
            return true;
          }
          return false;
        },
      },
      {
        message: '',
        trigger: 'blur',
        async validator() {
          if (!formData.alias_name || !formData.version || !formData.character_set) return true;
          try {
            const data = await checkDbModuleUnique({
              bk_biz_id: String(bizId),
              cluster_type: clusterType.value,
              db_module_name: `${formData.alias_name}`,
            });
            return data.is_unique
              ? true
              : t('该名称已被占用（{type} ：{version}）', {
                  type: clusterTypeInfos[clusterType.value].name,
                  version: formData.version,
                });
          } catch {
            return false;
          }
        },
      },
    ],
  };

  // 操作系统版本列表
  const { data: operatingSystemVersionList, run: fetchSystemVersions } = useRequest(listSqlserverSystemVersion, {
    manual: true,
  });

  // 版本变化时重新获取操作系统版本、更新主从方式
  watch(
    () => formData.version,
    (version) => {
      if (version) {
        formData.haMode = Number(version.slice(-4)) > 2017 ? 'always_on' : 'mirroring';
        fetchSystemVersions({ sqlserver_version: version });
      }
    },
    { immediate: true },
  );

  // 参数配置 Tab — 用 db_version 作为渲染 key，版本切换时强制重建整个 BkTab 及其子组件
  const activeConfType = ref('dbconf');
  const tabRenderKey = ref(random());
  const confTabs = ref<ServiceReturnType<typeof getListClusterModuleConfFiles>>([]);

  const { run: fetchConfTabs } = useRequest(getListClusterModuleConfFiles, {
    manual: true,
    onSuccess(res) {
      const rawConfTabs = res || [];
      if (formData.version) {
        Object.assign(rawConfTabs[0], { conf_file: formData.version, conf_type: 'dbconf', name: formData.version });
      }
      confTabs.value = rawConfTabs;
      tabRenderKey.value = random();
    },
  });

  watch(
    () => formData.version,
    () => {
      fetchConfTabs({
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        deploy_versions: JSON.stringify({ db_version: formData.version }),
        meta_cluster_type: clusterType.value,
      });
    },
  );

  // 每个 confType 对应一个 ParamTable 实例
  const tableRefs = ref<Record<string, InstanceType<typeof ParamTable>>>({});
  const setTableRef = (name: string, el: any) => {
    if (el) {
      tableRefs.value[name] = el;
    }
  };

  /** 所有 Tab 的总计已修改数量 */
  const totalChangedCount = computed(() =>
    Object.values(tableRefs.value).reduce((sum, ref) => sum + (ref?.changedCount ?? 0), 0),
  );

  /** 每个 Tab 的已修改数量（用于 Tab 小黄点） */
  const tabChangedCountMap = computed(() => {
    const map: Record<string, number> = {};
    confTabs.value.forEach((tab) => {
      const tableRef = tableRefs.value[tab.name];
      map[tab.conf_file] = tableRef?.changedCount ?? 0;
    });
    return map;
  });

  // 创建模块 + 绑定配置
  let latestModuleId = 0;

  /** 提交 */
  const handleSubmit = async () => {
    isSubmitting.value = true;
    try {
      await formRef.value?.validate();

      // 新建模块
      const createResult = await createModules({
        alias_name: formData.alias_name,
        biz_id: bizId,
        cluster_type: clusterType.value,
        db_module_name: formData.alias_name,
      });
      if (createResult.db_module_id) {
        latestModuleId = createResult.db_module_id;

        // 绑定数据库配置
        await saveModulesDeployInfo({
          bk_biz_id: bizId,
          conf_items: [
            {
              conf_name: 'charset',
              conf_value: formData.character_set,
              description: t('字符集'),
              op_type: 'update',
            },
            {
              conf_name: 'db_version',
              conf_value: formData.version,
              description: t('数据库版本'),
              op_type: 'update',
            },
            {
              conf_name: 'buffer_percent',
              conf_value: `${formData.memoryAllocationRatio}`,
              description: t('实际内存分配比率'),
              op_type: 'update',
            },
            {
              conf_name: 'max_remain_mem_gb',
              conf_value: String(formData.maxSystemReservedMemory),
              description: t('最大系统保留内存'),
              op_type: 'update',
            },
            {
              conf_name: 'sync_type',
              conf_value: formData.haMode,
              description: t('主从方式'),
              op_type: 'update',
            },
            {
              conf_name: 'system_version',
              conf_value: formData.operatingSystemVersion.map((v) => v.replace(/\s*/g, '')).join(','),
              description: t('操作系统版本'),
              op_type: 'update',
            },
          ],
          conf_type: 'deploy',
          level_name: 'module',
          level_value: createResult.db_module_id,
          meta_cluster_type: clusterType.value,
          version: 'deploy_info',
        });

        // 绑定各 tab 参数配置
        const bindTasks = Object.values(tableRefs.value)
          .filter((ref) => ref?.hasChange?.())
          .map((ref) => ref.bindConfigParameters());
        await Promise.all(bindTasks);
      }

      window.changeConfirm = false;

      // 保存选中的树节点状态，确保跳转后树能自动选中新模块
      saveConfigureState({
        selectedParentId: `app-${bizId}`,
        selectedTreeId: latestModuleId ? `module-${latestModuleId}` : '',
      });

      router.push({
        name: 'DbConfigureList',
        params: {
          clusterType: clusterType.value,
          parentId: `app-${bizId}`,
          treeId: latestModuleId ? `module-${latestModuleId}` : '',
        },
      });
    } catch {
      // 模块已建好但部署信息 / 参数绑定失败（接口错误已由请求层提示）：不能停在当前页让用户重复提交，提示后跳到新模块补全
      if (latestModuleId) {
        messageError(t('模块已创建_但部分配置保存失败_请在模块配置中检查并补全'));
        window.changeConfirm = false;
        saveConfigureState({
          selectedParentId: `app-${bizId}`,
          selectedTreeId: `module-${latestModuleId}`,
        });
        router.push({
          name: 'DbConfigureList',
          params: {
            clusterType: clusterType.value,
            parentId: `app-${bizId}`,
            treeId: `module-${latestModuleId}`,
          },
        });
      }
    }
    isSubmitting.value = false;
  };

  /** 重置 */
  const handleReset = () => {
    Object.assign(formData, getFormData());
    Object.values(tableRefs.value).forEach((ref) => ref?.handleReset?.());
    nextTick(() => {
      window.changeConfirm = false;
    });
  };

  /** 取消 */
  const handleCancel = () => {
    emits('routerBack');
  };
</script>

<style lang="less" scoped>
  .create-module-page {
    padding-bottom: 20px;

    :deep(.bk-form-item) {
      max-width: 690px;
    }
  }

  .module-info-card {
    padding: 24px;
    background: #fff;
    border-radius: 2px;
    box-shadow: 0 2px 4px 0 rgb(25 25 41 / 5%);
  }

  .form-item-name {
    :deep(.hint-warning) {
      color: rgb(255 156 1);
    }
  }

  .module-name-row {
    display: flex;
    column-gap: 12px;
    align-items: center;

    .module-name-input {
      width: 420px;
      flex-shrink: 0;
    }
  }

  .db-config-row {
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    gap: 12px;
    width: 100%;
    min-width: 0;

    > * {
      min-width: 140px;
    }

    .version-select-inline {
      width: auto;
      min-width: 268px;
    }

    .ha-mode-input {
      min-width: 180px;
    }

    .charset-select-inline {
      min-width: 220px;
    }

    .os-version-select-inline {
      min-width: 420px;
    }

    .memory-allocation-ratio-input {
      min-width: 180px;
    }

    .reserved-memory-input {
      min-width: 220px;
    }

    .custom-form-item {
      margin-bottom: 0;

      :deep(.bk-form-content) {
        margin-bottom: 0;
      }
    }
  }

  .param-config-wrapper {
    margin-top: 16px;
    background: #fff;
    border-radius: 2px;
    box-shadow: 0 2px 4px 0 rgb(25 25 41 / 5%);

    /* Tab 头吸附：整页滚动到参数区时保持可见，明确当前配置的是哪一部分；
       底色必须不透明，否则表体会从吸顶区域透出来。
       top 取负的内容区上内边距：滚动容器按 padding box 裁剪内容，sticky 的 top: 0 却相对 content box，
       不抵消这段 padding 就会留出一条缝，表体行会从那道缝里露到 Tab 条上方 */
    :deep(.bk-tab-header) {
      position: sticky;
      top: calc(-1 * var(--db-content-padding-top, 0px));
      z-index: 99;
      background: #f0f1f5;
    }

    :deep(.bk-tab-content) {
      padding: 16px 16px 0;
    }
  }

  .total-change-stats {
    margin-left: 16px;
    font-size: 13px;
    line-height: 20px;
    color: #63656e;

    .change-count {
      margin: 0 2px;
      font-weight: 700;
      color: #f59500;
    }
  }

  .stats-tips {
    margin-left: 8px;
    font-size: 12px;
    line-height: 20px;
    color: #979ba5;
  }

  .tab-modified-dot {
    display: inline-block;
    width: 8px;
    height: 8px;
    margin-left: 4px;
    background: #f59500;
    border-radius: 50%;
  }

  /* 导航栏：集群类型标签 + 业务信息（与全局配置详情页同形） */
  .create-module-nav {
    display: inline-flex;
    gap: 8px;
    margin-left: 8px;
    align-items: center;
  }

  .create-module-nav-desc {
    position: relative;
    padding-left: 8px;
    font-family: 'Microsoft YaHei', sans-serif;
    font-size: 14px;
    line-height: 22px;
    color: #979ba5;
  }

  .create-module-nav-desc::before {
    position: absolute;
    top: 50%;
    left: 0;
    width: 1px;
    height: 16px;
    background: #dcdee5;
    content: '';
    transform: translateY(-50%);
  }
</style>
