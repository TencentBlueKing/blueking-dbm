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
  <div class="domain-table">
    <!-- row-key 不能用 set_id：set_id 是正在编辑的集群ID，值一变整行就会重建；行数据上没有 index 字段，会回退到 rowIndex -->
    <PrimaryTable
      class="domain-address"
      :columns="columns"
      :data="tableData"
      :empty="t('请选择业务和DB模块名')"
      row-key="index" />
    <EditTagDialog
      :biz-id="bizId"
      :domain="editingRowIndex !== undefined ? domains[editingRowIndex]?.set_id || '' : ''"
      :is-show="editingRowIndex !== undefined"
      :tags="editingTags"
      @close="handleCloseTagDialog"
      @confirm="handleTagConfirm" />
  </div>
</template>

<script setup lang="tsx">
  import { Form } from 'bkui-vue';
  import type { PrimaryTableCol } from 'tdesign-vue-next';
  import { useI18n } from 'vue-i18n';

  import { checkDomainRepeat } from '@services/source/ticket.tsx';

  import { useTicketModifyState } from '@hooks';

  import { ClusterTypes } from '@common/const/clusterTypes.ts';
  import { clusterNameFormatRegx, clusterNameSymbolRegx } from '@common/regex';

  import BatchEditTag from '@views/db-manage/common/deploy-cluster-tag/components/BatchEditTag.vue';
  import EditTagDialog from '@views/db-manage/common/deploy-cluster-tag/components/EditTagDialog.vue';
  import TagDisplay from '@views/db-manage/common/deploy-cluster-tag/Index.vue';
  import { getDomainStrategy } from '@views/db-manage/utils/getDomainPreview.ts';

  import ClusterIdBatchEdit from './ClusterIdBatchEdit.vue';
  import ClusterNameBatchEdit from './ClusterNameBatchEdit.vue';

  type FormItem = InstanceType<typeof Form.FormItem>;

  interface Domain {
    [key: string]: string | Record<string, string>[] | undefined;
    domain: string;
    name: string;
    set_id: string;
    /** 提单时设置的集群标签（单键对象数组） */
    tags?: Record<string, string>[];
  }

  interface Props {
    appAbbr: string;
    /** 标签候选查询的业务 ID */
    bizId: number | '';
  }

  const props = defineProps<Props>();
  const domains = defineModel<Array<Domain>>('domains', {
    default: () => [],
  });

  const { t } = useI18n();
  // 调整申请模式只放开资源申请条件，域名设置只读
  const isAdjustApply = Boolean(useTicketModifyState()?.isAdjustApply);

  const rules = {
    set_id: [
      {
        message: '',
        required: true,
        trigger: 'blur',
        validator: (val: string) => !!val,
      },
      // {
      //   message: t('最大长度为m', { m: 63 }),
      //   trigger: 'blur',
      //   validator: (val: string) => val.length <= 63,
      // },
      {
        message: t('不能以连字符开头或结尾'),
        trigger: 'blur',
        validator: (val: string) => clusterNameFormatRegx.test(val),
      },
      {
        message: t('格式不正确，请勿使用中文、大写、空格、下划线或特殊符号'),
        trigger: 'blur',
        validator: (val: string) => clusterNameSymbolRegx.test(val),
      },
      {
        message: t('集群ID重复'),
        trigger: 'blur',
        validator: (val: string) => clusterIdKeys.value.filter((item) => item === val).length < 2,
      },
      {
        message: t('该域名已被占用，请修改集群标识'),
        trigger: 'blur',
        validator: (val: string) => {
          if (!props.appAbbr) {
            return true;
          }
          return checkDomainRepeat({
            cluster_type: ClusterTypes.MONGO_REPLICA_SET,
            db_app_abbr: props.appAbbr,
            domains: [val],
          }).then((result) => {
            return !result[0].validate;
          });
        },
      },
    ],
    // name: [
    //   {
    //     required: true,
    //     message: t('必填项'),
    //     trigger: 'change',
    //   },
    //   {
    //     message: t('最大长度为m', { m: 63 }),
    //     trigger: 'blur',
    //     validator: (val: string) => val.length <= 63,
    //   },
    //   {
    //     message: t('集群ID重复'),
    //     trigger: 'blur',
    //     validator: (val: string) => clusterNameKeys.value.filter(item => item === val).length < 2,
    //   },
    // ],
  };

  const columns: PrimaryTableCol[] = [
    {
      colKey: 'serial-number',
      title: t('序号'),
      width: 80,
    },
    {
      cell: (_, { row }) => getDomainDisplay(row.set_id),
      colKey: 'domain',
      title: t('主域名'),
      width: 200,
    },
    {
      cell: (_, { rowIndex }) => (
        <bk-form-item
          key={rowIndex}
          ref={(el: unknown) => setFormItemRef(clusterIdRefs, el, rowIndex)}
          class={{
            'cell-item': true,
            'domain-address-item-empty': !domains.value[rowIndex]?.set_id,
          }}
          errorDisplayType='tooltips'
          label-width={0}
          property={`details.replica_sets.${rowIndex}.set_id`}
          rules={rules.set_id}>
          <db-input
            v-bk-tooltips={{
              content: t('仅支持小写字母、数字、连字符，同时会参与集群域名生成，创建后不可改'),
              placement: 'top',
              theme: 'light',
              trigger: 'click',
            }}
            disabled={isAdjustApply}
            maxlength={63}
            model-value={domains.value[rowIndex]?.set_id}
            placeholder={t('请输入')}
            show-word-limit
            onInput={(value: string) => handleChangeCellValue(value, rowIndex, 'set_id')}>
            {{
              suffix: () => domains.value[rowIndex]?.set_id && <span class='domain-address-placeholder ml-4'></span>,
            }}
          </db-input>
        </bk-form-item>
      ),
      colKey: 'set_id',
      minWidth: 300,
      title: () => (
        <div class='table-custom-label'>
          {t('集群ID')}
          {tableData.value.length !== 0 && !isAdjustApply && (
            <span v-bk-tooltips={t('批量录入')}>
              <ClusterIdBatchEdit onChange={(value) => handleBatchEdit(value, 'set_id')} />
            </span>
          )}
          <span class='required-mark ml-4'>*</span>
        </div>
      ),
    },
    {
      cell: (_, { rowIndex }) => (
        <bk-form-item
          key={rowIndex}
          ref={(el: unknown) => setFormItemRef(clusterNameRefs, el, rowIndex)}
          class='cell-item'
          errorDisplayType='tooltips'
          label-width={0}
          property={`details.replica_sets.${rowIndex}.name`}>
          <db-input
            disabled={isAdjustApply}
            model-value={domains.value[rowIndex]?.name}
            placeholder={t('请输入')}
            onInput={(value: string) => handleChangeCellValue(value, rowIndex, 'name')}
          />
        </bk-form-item>
      ),
      colKey: 'name',
      minWidth: 300,
      title: () => (
        <div class='table-custom-label'>
          {t('集群名称')}
          {tableData.value.length !== 0 && !isAdjustApply && (
            <span v-bk-tooltips={t('批量录入')}>
              <ClusterNameBatchEdit onChange={(value) => handleBatchEdit(value, 'name')} />
            </span>
          )}
        </div>
      ),
    },
    {
      cell: (_, { rowIndex }) => renderTagCell(rowIndex),
      colKey: 'tags',
      minWidth: 200,
      title: () => (
        <div class='table-custom-label'>
          {t('集群标签')}
          {tableData.value.length !== 0 && !isAdjustApply && (
            <BatchEditTag
              bizId={props.bizId}
              class='ml-4'
              onChange={handleBatchTagConfirm}
            />
          )}
        </div>
      ),
    },
  ];

  // form-item refs 按行号存，行卸载时移除
  const clusterIdRefs = new Map<number, FormItem>();
  const clusterNameRefs = new Map<number, FormItem>();

  // 没有 appName 则不展示 table 数据
  const tableData = computed(() => {
    if (props.appAbbr) {
      return domains.value;
    }
    return [];
  });
  const clusterIdKeys = computed(() => tableData.value.map((item) => item.set_id));
  // const clusterNameKeys = computed(() => tableData.value.map(item => item.name));

  const setFormItemRef = (refs: Map<number, FormItem>, el: unknown, rowIndex: number) => {
    if (el) {
      refs.set(rowIndex, el as FormItem);
    } else {
      refs.delete(rowIndex);
    }
  };

  // 提交用的域名与表格展示共用同一套域名策略，避免两处拼法漂移
  const getMasterDomainSegment = () =>
    getDomainStrategy(ClusterTypes.MONGO_REPLICA_SET)({
      clusterName: '',
      clusterType: ClusterTypes.MONGO_REPLICA_SET,
      dbAppAbbr: props.appAbbr,
    }).masterDomain;

  const generateDomian = (setId: string) => {
    const { prefix, suffix } = getMasterDomainSegment();
    return `${prefix}${setId}${suffix}`;
  };

  const handleBatchEdit = (values: string[], fieldName: keyof Domain) => {
    if (values.length !== 0) {
      const newDomains = domains.value;
      newDomains.forEach((item, index) => {
        if (values[index] !== undefined) {
          newDomains[index][fieldName] = values[index];

          // 主域名根据集群ID自动生成
          if (fieldName === 'set_id') {
            newDomains[index].domain = generateDomian(values[index]);
          }
        }
      });
      domains.value = newDomains;
      // 校验集群ID信息
      nextTick(() => {
        if (fieldName === 'set_id') {
          clusterIdRefs.forEach((item) => item?.validate?.());
        } else {
          clusterNameRefs.forEach((item) => item?.validate?.());
        }
      });
    }
  };

  const handleChangeCellValue = (value: string, index: number, fieldName: keyof Domain) => {
    const newDomains = domains.value;
    newDomains[index][fieldName] = value;

    // 主域名根据集群ID自动生成
    if (fieldName === 'set_id') {
      newDomains[index].domain = generateDomian(value);
    }

    domains.value = newDomains;
  };

  // 「集群标签」编辑弹窗：undefined 表示未打开
  const editingRowIndex = ref<number>();
  const editingTags = computed(() =>
    editingRowIndex.value === undefined ? [] : (domains.value[editingRowIndex.value]?.tags ?? []),
  );

  const handleEditTag = (rowIndex: number) => {
    editingRowIndex.value = rowIndex;
  };

  const handleCloseTagDialog = () => {
    editingRowIndex.value = undefined;
  };

  /** 弹窗确定：把标签写回当前行，不影响其他行 */
  const handleTagConfirm = (tags: Record<string, string>[]) => {
    if (editingRowIndex.value === undefined) {
      return;
    }
    const newDomains = [...domains.value];
    newDomains[editingRowIndex.value] = { ...newDomains[editingRowIndex.value], tags };
    domains.value = newDomains;
    editingRowIndex.value = undefined;
  };

  /** 统一设置：把标签写回所有行 */
  const handleBatchTagConfirm = (tags: Record<string, string>[]) => {
    domains.value = domains.value.map((item) => ({ ...item, tags: [...tags] }));
  };

  /** 渲染「集群标签」列：标签只读展示 + 编辑图标 */
  const renderTagCell = (rowIndex: number) => (
    <div class='cluster-tag-cell'>
      <TagDisplay tags={domains.value[rowIndex]?.tags} />
      {!isAdjustApply && (
        <db-icon
          v-bk-tooltips={t('编辑标签')}
          class='tag-edit-icon'
          type='edit'
          onClick={() => handleEditTag(rowIndex)}
        />
      )}
    </div>
  );

  const getDomainDisplay = (domain: string) => {
    const { prefix, suffix } = getMasterDomainSegment();
    return `${prefix}${domain || '{' + t('集群标识') + '}'}${suffix}`;
  };
</script>

<style lang="less">
  .domain-table {
    .t-table {
      .bk-form-content {
        margin-left: 0 !important;
      }
    }

    .table-custom-label {
      display: flex;
      align-items: center;

      .required-mark {
        color: #ea3636;
      }
    }

    .domain-address {
      // display: flex;
      // align-items: center;

      // > span {
      //   flex-shrink: 0;
      // }

      .cell-item {
        margin-bottom: 0;

        .bk-form-label {
          display: none;
        }

        .domain-address-placeholder {
          display: none;
        }

        &.is-error {
          .domain-address-placeholder {
            display: inline;
          }
        }
      }

      .domain-address-item-empty {
        .bk-form-error-tips {
          display: none;
        }
      }
    }

    .cluster-tag-cell {
      display: flex;
      align-items: flex-start;

      .tag-edit-icon {
        margin-left: 8px;
        font-size: 14px;
        line-height: 20px;
        color: #3a84ff;
        cursor: pointer;
        flex-shrink: 0;
      }
    }
  }
</style>
