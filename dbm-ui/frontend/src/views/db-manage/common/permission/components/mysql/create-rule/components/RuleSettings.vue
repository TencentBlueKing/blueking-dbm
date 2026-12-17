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
  <DbForm
    ref="formRef"
    class="rule-form"
    form-type="vertical"
    :model="formData"
    :rules="rules">
    <BkAlert
      class="mb-16"
      closable
      theme="warning"
      :title="t('修改成功后，不会影响已授权的实例，新增的授权将会按照最新的配置生效')" />
    <BkFormItem
      :label="t('账号名')"
      property="account_id"
      required>
      <DbSelect
        ref="selectRef"
        v-model="formData.account_id"
        :clearable="false"
        filterable
        :remote-method="handleSearchAccount"
        :scroll-loading="isLoading"
        @scroll-end="handleLoadMore"
        @toggle="handleToggleSelect">
        <DbOption
          v-for="item of accounts"
          :key="item.account_id"
          :label="item.user"
          :value="item.account_id" />
      </DbSelect>
    </BkFormItem>
    <BkFormItem
      :label="t('访问DB')"
      property="access_db"
      required
      :rules="rules.access_db">
      <DbInput
        v-model="formData.access_db"
        :maxlength="100"
        :placeholder="t('请输入访问DB名_支持 % 通配符_多个使用英文逗号_分号或换行分隔')"
        :rows="4"
        type="textarea" />
    </BkFormItem>
    <BkFormItem
      class="rule-form-item"
      :label="t('权限设置')"
      property="privilege">
      <template #label>
        {{ t('权限设置') }}
        <BkCheckbox
          class="top-check-all"
          :indeterminate="topAllCheckedboxIndeterminate"
          :model-value="topAllCheckedboxValue"
          @change="(value: boolean) => handleTopSelectedAll(value)">
          {{ t('全选') }}
        </BkCheckbox>
      </template>
      <div class="rule-setting-box">
        <BkFormItem label="DML">
          <div class="rule-form-row">
            <BkCheckbox
              class="check-all"
              :indeterminate="getAllCheckedboxIndeterminate('dml')"
              :model-value="getAllCheckedboxValue('dml')"
              @change="(value: boolean) => handleSelectedAll('dml', value)">
              {{ t('全选') }}
            </BkCheckbox>
            <BkCheckboxGroup
              v-model="formData.privilege.dml"
              class="rule-form-checkbox-group">
              <BkCheckbox
                v-for="dmlItem of ruleSettingsConfig.dbOperations.dml"
                :key="dmlItem"
                :label="dmlItem">
                {{ dmlItem }}
              </BkCheckbox>
            </BkCheckboxGroup>
          </div>
        </BkFormItem>
        <BkFormItem label="DDL">
          <div class="rule-form-row">
            <BkCheckbox
              class="check-all"
              :indeterminate="getAllCheckedboxIndeterminate('ddl')"
              :model-value="getAllCheckedboxValue('ddl')"
              @change="(value: boolean) => handleSelectedAll('ddl', value)">
              {{ t('全选') }}
            </BkCheckbox>
            <BkCheckboxGroup
              v-model="formData.privilege.ddl"
              class="rule-form-checkbox-group">
              <BkCheckbox
                v-for="ddlItem of ruleSettingsConfig.dbOperations.ddl"
                :key="ddlItem"
                :label="ddlItem">
                {{ ddlItem }}
                <span
                  v-if="ruleSettingsConfig.ddlSensitiveWords?.includes(ddlItem)"
                  class="sensitive-tip">
                  {{ t('敏感') }}
                </span>
              </BkCheckbox>
            </BkCheckboxGroup>
          </div>
        </BkFormItem>
        <BkFormItem
          class="mb-0"
          :label="t('全局')">
          <div class="rule-form-row">
            <BkCheckbox
              class="check-all"
              :indeterminate="getAllCheckedboxIndeterminate('glob')"
              :model-value="getAllCheckedboxValue('glob')"
              @change="(value: boolean) => handleSelectedAll('glob', value)">
              {{ t('全选') }}
            </BkCheckbox>
            <BkCheckboxGroup
              v-model="formData.privilege.glob"
              class="rule-form-checkbox-group">
              <BkCheckbox
                v-for="globItem of ruleSettingsConfig.dbOperations.glob"
                :key="globItem"
                :label="globItem">
                {{ globItem }}
                <span class="sensitive-tip">{{ t('敏感') }}</span>
              </BkCheckbox>
            </BkCheckboxGroup>
          </div>
        </BkFormItem>
      </div>
    </BkFormItem>
  </DbForm>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getPermissionRules, queryAccountRules } from '@services/source/mysqlPermissionAccount';
  import type {
    AccountRule,
    AccountRulePrivilege,
    AccountRulePrivilegeKey,
    PermissionRuleAccount,
  } from '@services/types/permission';

  import type { AccountTypes } from '@common/const';

  interface Props {
    accountType: AccountTypes;
    isEdit: boolean;
    ruleSettingsConfig: {
      dbOperations: AccountRulePrivilege;
      ddlSensitiveWords: string[];
    };
    rulesFormData: {
      afterChange: AccountRule;
      beforeChange: AccountRule;
    };
    /** 编辑 / 从行入口进入时已知的账号名，用于懒加载下的回显兜底 */
    userName?: string;
  }

  interface Exposes {
    getValue: () => Promise<{
      accountRule: AccountRule;
      userName: string;
    }>;
  }

  const props = withDefaults(defineProps<Props>(), {
    userName: '',
  });

  const { t } = useI18n();

  const formRef = ref();
  const selectRef = useTemplateRef('selectRef');
  const formData = reactive<AccountRule>({
    access_db: '',
    account_id: null,
    privilege: {
      ddl: [],
      dml: [],
      glob: [],
    },
  });
  const accounts = ref<PermissionRuleAccount[]>([]);
  const existDBs = ref<string[]>([]);

  /**
   * 判断单个访问 DB 是否为 % 或 * 单独使用（未指定具体 DB 范围）
   */
  const checkWildcardAlone = (db: string) => db === '%' || db === '*';

  /**
   * 判断单个访问 DB 的匹配范围是否包含系统库 mysql
   * % 视为多字符通配符，_ 视为单字符通配符，忽略大小写整体匹配 mysql
   */
  const checkAccessDBContainMysql = (db: string) => {
    if (!db) {
      return false;
    }
    const pattern = new RegExp(`^${db.replace(/%/g, '.*').replace(/_/g, '.')}$`, 'i');
    return pattern.test('mysql');
  };

  const rules = {
    access_db: [
      {
        message: t('访问 DB 不能为空'),
        required: true,
        trigger: 'blur',
        validator: (value: string) => {
          const dbs = value.split(/[\n;,]/);
          return _.every(dbs, (item) => !!item.trim());
        },
      },
      {
        message: t('编辑时只能单个，且不能有分隔符'),
        required: true,
        trigger: 'blur',
        validator: (value: string) => {
          if (props.isEdit) {
            return !new RegExp(/\n|;/g).test(value);
          }
          return true;
        },
      },
      {
        message: t('% 和 * 不能单独使用_请指定具体 DB 范围'),
        required: true,
        trigger: 'blur',
        validator: (value: string) => {
          const dbs = value.split(/[\n;,]/);
          return _.every(dbs, (item) => (!item ? true : !checkWildcardAlone(item)));
        },
      },
      {
        message: t('访问 DB 名必须合法'),
        required: true,
        trigger: 'blur',
        validator: (value: string) => {
          if (/^\*$/.test(value)) {
            return true;
          }
          const dbs = value.split(/[\n;,]/);
          return _.every(dbs, (item) =>
            !item
              ? true
              : /^[a-zA-Z0-9%]([a-zA-Z0-9_%-])*[a-zA-Z0-9%]$/.test(item) && /^(?!stage_truncate).*/.test(item),
          );
        },
      },
      {
        message: t('访问 DB 不能包含系统库 mysql'),
        required: true,
        trigger: 'blur',
        validator: (value: string) => {
          const dbs = value.split(/[\n;,]/).map((item) => item.trim());
          return _.every(dbs, (item) => (!item ? true : !checkAccessDBContainMysql(item)));
        },
      },
      {
        message: () => t('该账号下已存在xx规则', [existDBs.value.join(',')]),
        required: true,
        trigger: 'blur',
        validator: async () => {
          existDBs.value = [];
          const user = accounts.value.find((item) => item.account_id === formData.account_id)?.user;
          if (props.rulesFormData.beforeChange.access_db === formData.access_db) {
            return true;
          }
          const dbs = formData.access_db
            .replace(/\n|;/g, ',')
            .split(',')
            .filter((db) => db);

          if (!user || dbs.length === 0) {
            return false;
          }

          const { results } = await queryAccountRules({
            access_dbs: dbs,
            account_type: props.accountType,
            user,
          });
          const intersection =
            results
              .find((item) => item.account.user === user)
              ?.rules.filter((ruleItem) => dbs.includes(ruleItem.access_db)) || [];
          existDBs.value = intersection.map((item) => item.access_db);
          return !intersection.length;
        },
      },
    ],
    privilege: [
      {
        message: t('请设置权限'),
        trigger: 'change',
        validator: () => {
          const { ddl, dml, glob } = formData.privilege;
          return ddl.length !== 0 || dml.length !== 0 || glob.length !== 0;
        },
      },
    ],
  };

  const getAllCheckedboxValue = (key: AccountRulePrivilegeKey) =>
    formData.privilege[key].length === props.ruleSettingsConfig.dbOperations[key].length;

  const topAllCheckedboxValue = computed(() =>
    (['ddl', 'dml', 'glob'] as AccountRulePrivilegeKey[]).every(getAllCheckedboxValue),
  );

  const getAllCheckedboxIndeterminate = (key: AccountRulePrivilegeKey) =>
    formData.privilege[key].length > 0 &&
    formData.privilege[key].length !== props.ruleSettingsConfig.dbOperations[key].length;

  const topAllCheckedboxIndeterminate = computed(() =>
    (['ddl', 'dml', 'glob'] as AccountRulePrivilegeKey[]).some(getAllCheckedboxIndeterminate),
  );

  /**
   * 账号下拉懒加载：分页拉取账号规则聚合出的账号，避免全量请求
   */
  const PAGE_SIZE = 20;
  const pagination = reactive({
    count: 0,
    offset: 0,
  });
  let searchKeyword = '';

  const { loading: isLoading, run: getPermissionRulesRun } = useRequest(getPermissionRules, {
    manual: true,
    onSuccess({ count, results }, [params]) {
      // 过期响应直接丢弃：请求发起时的关键字 / offset 与当前状态任一不一致即视为过期
      if ((params.user || '') !== searchKeyword || params.offset !== pagination.offset) {
        return;
      }
      pagination.count = count;
      accounts.value = _.uniqBy([...accounts.value, ...results.map((item) => item.account)], 'account_id');
    },
  });

  const fetchAccounts = (offset: number) => {
    getPermissionRulesRun({
      account_type: props.accountType,
      bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
      limit: PAGE_SIZE,
      offset,
      ...(searchKeyword ? { user: searchKeyword } : {}),
    });
  };

  /**
   * 远程搜索账号名（带防抖）
   */
  const handleSearchAccount = _.debounce((keyword: string) => {
    searchKeyword = keyword.trim();
    pagination.offset = 0;
    pagination.count = 0;
    // 搜索重置已加载列表，仅保留种子账号（编辑态回显需要）
    accounts.value = props.userName ? accounts.value.filter((item) => item.account_id === formData.account_id) : [];
    fetchAccounts(0);
  }, 300);

  /**
   * 触底加载下一页
   */
  const handleLoadMore = () => {
    if (isLoading.value || pagination.offset + PAGE_SIZE >= pagination.count) {
      return;
    }
    pagination.offset += PAGE_SIZE;
    fetchAccounts(pagination.offset);
  };

  /**
   * 下拉内容不足以滚动时自动续拉下一页
   * （后端按规则条数分页、前端按账号展示，一页可能聚合不出足够撑满可视区的账号数；
   * 由 isLoading 的 watch 在每次请求结束后再次触发，形成链式填充直至可滚动或数据加载完）
   */
  const autoFillIfNotScrollable = () => {
    // 下拉未展开时无需处理
    if (!selectRef.value?.isPopoverShow) {
      return;
    }
    const dropdownEl = selectRef.value?.contentRef?.querySelector('.dbm-select-dropdown');
    // 可滚动即达标；数据加载完则停止
    if (
      !dropdownEl ||
      dropdownEl.scrollHeight > dropdownEl.clientHeight ||
      pagination.offset + PAGE_SIZE >= pagination.count
    ) {
      return;
    }
    handleLoadMore();
  };

  watch(isLoading, (loading) => {
    if (!loading) {
      // 渲染完成后再测量
      nextTick(autoFillIfNotScrollable);
    }
  });

  /**
   * 下拉展开时启动自动续拉检测
   */
  const handleToggleSelect = (isShow: boolean) => {
    if (isShow) {
      nextTick(autoFillIfNotScrollable);
    }
  };

  watch(
    () => props.rulesFormData,
    () => {
      const sourceData = props.rulesFormData.afterChange.account_id
        ? props.rulesFormData.afterChange
        : props.rulesFormData.beforeChange;
      // _.merge 对数组按索引合并，privilege 子数组会把上一条规则的勾选留下来，
      // 从「编辑」切到「添加」时尤其明显：用户以为新开了空白规则，实际带着上一条的权限。
      // 这里按 key 整体重建 privilege，确保三个子数组都被替换而不是被合并
      Object.assign(formData, _.cloneDeep(sourceData));
      formData.privilege = {
        ddl: [],
        dml: [],
        glob: [],
        ...(_.cloneDeep(sourceData.privilege) as Partial<AccountRulePrivilege>),
      };
    },
    { immediate: true },
  );

  const handleSelectedAll = (key: AccountRulePrivilegeKey, value: boolean) => {
    formData.privilege[key] = value ? [...props.ruleSettingsConfig.dbOperations[key]] : [];
  };

  const handleTopSelectedAll = (value: boolean) => {
    formData.privilege = value ? _.cloneDeep(props.ruleSettingsConfig.dbOperations) : { ddl: [], dml: [], glob: [] };
  };

  // 编辑 / 行入口进入时，把已选账号作为种子数据，保证懒加载下能正常回显
  watch(
    [() => props.userName, () => formData.account_id],
    () => {
      if (!props.userName || !formData.account_id) {
        return;
      }
      if (accounts.value.some((item) => item.account_id === formData.account_id)) {
        return;
      }
      accounts.value.unshift({
        account_id: formData.account_id,
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        create_time: '',
        creator: '',
        password: '',
        user: props.userName,
      });
    },
    { immediate: true },
  );

  fetchAccounts(0);

  defineExpose<Exposes>({
    getValue: () =>
      formRef.value.validate().then(() => ({
        accountRule: formData,
        userName: accounts.value.find((item) => item.account_id === formData.account_id)?.user || '',
      })),
  });
</script>

<style lang="less" scoped>
  .rule-form {
    padding: 18px 24px;

    .rule-setting-box {
      padding: 16px 0 16px 16px;
      background: #f5f7fa;
      border-radius: 2px;
    }

    .rule-form-item {
      :deep(.bk-form-label) {
        font-weight: bold;
        color: @title-color;

        &::after {
          position: absolute;
          top: 0;
          width: 14px;
          line-height: 24px;
          color: @danger-color;
          text-align: center;
          content: '*';
        }
      }
    }

    .rule-form-row {
      display: flex;
      width: 100%;
      align-items: flex-start;

      .rule-form-checkbox-group {
        display: flex;
        flex: 1;
        flex-wrap: wrap;

        .bk-checkbox {
          min-width: 33.33%;
          margin-bottom: 16px;
          margin-left: 0;

          .sensitive-tip {
            height: 16px;
            padding: 0 4px;
            font-size: 10px;
            line-height: 16px;
            color: #fe9c00;
            text-align: center;
            background: #fff3e1;
            border-radius: 2px;
          }
        }
      }

      .check-all {
        position: relative;
        width: 48px;
        margin-right: 48px;

        :deep(.bk-checkbox-label) {
          word-break: keep-all;
        }

        &::after {
          position: absolute;
          top: 50%;
          right: -24px;
          width: 1px;
          height: 14px;
          background-color: #c4c6cc;
          content: '';
          transform: translateY(-50%);
        }
      }
    }

    :deep(.bk-form-label) {
      .top-check-all {
        position: absolute;
        right: 0;
      }
    }
  }
</style>
