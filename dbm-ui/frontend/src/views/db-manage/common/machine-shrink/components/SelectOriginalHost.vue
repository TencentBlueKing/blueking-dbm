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
  <DbDialog
    v-model:is-show="isShow"
    quick-close
    :title="t('手动添加节点 IP')"
    :width="1100">
    <PrimaryTable
      class="mb-16"
      :columns="tableColumns"
      :data="originalNodeList"
      :max-height="tableMaxHeight"
      row-key="bk_host_id"
      @row-click="handleRowClick" />
    <template #footer>
      <I18nT
        class="mr-16"
        keypath="已选n台_共nG"
        scope="global"
        tag="span">
        <span
          class="number"
          style="color: #3a84ff">
          {{ Object.values(checkedNodeMap).length }}
        </span>
        <span
          class="number"
          style="color: #2dcb56">
          {{ selectNodeDiskTotal }}
        </span>
      </I18nT>
      <BkButton
        style="width: 64px"
        theme="primary"
        @click="handleSubmit">
        {{ t('确定') }}
      </BkButton>
      <BkButton
        class="ml-8"
        style="width: 64px"
        @click="handleClose">
        {{ t('取消') }}
      </BkButton>
    </template>
  </DbDialog>
</template>
<script lang="tsx">
  interface IModleValue {
    bk_host_id: number;
    cpu: number;
    disk: number;
    ip: string;
    mem: number;
    node_count: number;
    role?: string;
    role_set?: string[];
    status: number;
  }
</script>
<script setup lang="tsx" generic="T extends IModleValue">
  import { Checkbox, type PrimaryTableCol, type TableRowData } from 'tdesign-vue-next';
  import { computed, shallowRef, watch } from 'vue';
  import { useI18n } from 'vue-i18n';

  import RenderHostStatus from '@components/render-host-status/Index.vue';

  import RenderClusterRole from '@views/db-manage/common/RenderRole.vue';

  import type { TShrinkNode } from '../Index.vue';

  export interface Props {
    minHost: number;
    modelValue: TShrinkNode['hostList'];
    originalNodeList: TShrinkNode['originalNodeList'];
  }

  export type Emits = (e: 'change', value: TShrinkNode['originalNodeList']) => void;

  type IRowData = TShrinkNode['originalNodeList'][number];

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const isShow = defineModel<boolean>('isShow', {
    default: false,
  });

  const { t } = useI18n();

  const tableMaxHeight = ref<number | 'auto'>('auto');
  const checkedNodeMap = shallowRef<Record<number, IRowData>>({});
  const selectNodeDiskTotal = computed(() =>
    Object.values(checkedNodeMap.value).reduce((result, item) => result + item.disk, 0),
  );

  const checkNodeDisable = (node: IRowData) => {
    const options = {
      disabled: false,
      tooltips: {
        content: '',
        disabled: true,
      },
    };
    if (checkedNodeMap.value[node.bk_host_id]) {
      return options;
    }

    if (Object.values(checkedNodeMap.value).length >= props.originalNodeList.length - props.minHost) {
      options.disabled = true;
      options.tooltips.disabled = false;
      options.tooltips.content = t('节点至少保留n个', { n: props.minHost });
      return options;
    }

    return options;
  };

  const tableColumns: PrimaryTableCol[] = [
    {
      cell: (_, { row }) => {
        const disabledInfo = checkNodeDisable(row as IRowData);
        return (
          <span v-bk-tooltips={disabledInfo.tooltips}>
            <Checkbox
              checked={Boolean(checkedNodeMap.value[row.bk_host_id])}
              disabled={disabledInfo.disabled}
              style='vertical-align: middle; pointer-events: none;'
            />
          </span>
        );
      },
      colKey: 'row-select',
      // 全选最多只能选到「总数 - minHost」，勾选态按这个上限判定，否则 minHost ≥ 1 时表头永远不勾选
      title: () => (
        <Checkbox
          checked={
            props.originalNodeList.length - props.minHost > 0 &&
            Object.values(checkedNodeMap.value).length >= props.originalNodeList.length - props.minHost
          }
          onChange={handleSelectAll}
        />
      ),
      width: 60,
    },
    {
      colKey: 'ip',
      title: t('节点IP'),
    },
    {
      colKey: 'node_count',
      title: t('实例数量'),
    },
    {
      cell: (_, { row }) => {
        return <RenderClusterRole data={row.role_set || [row.role as string]} />;
      },
      colKey: 'role_set',
      title: t('类型'),
      width: 300,
    },
    {
      cell: (_, { row }) => <RenderHostStatus data={row.status} />,
      colKey: 'status',
      title: t('Agent状态'),
    },
    {
      cell: (_, { row }) => (row.cpu ? `${row.cpu} ${t('核')}` : '--'),
      colKey: 'cpu',
      title: 'CPU',
    },
    {
      cell: (_, { row }) => row.mem || '--',
      colKey: 'mem',
      title: t('内存_MB'),
    },
    {
      cell: (_, { row }) => row.disk || '--',
      colKey: 'disk',
      title: t('磁盘_GB'),
    },
  ];

  watch(
    () => props.modelValue,
    () => {
      checkedNodeMap.value = props.modelValue.reduce(
        (result, item) => ({
          ...result,
          [item.bk_host_id]: item,
        }),
        {},
      );
    },
    {
      immediate: true,
    },
  );

  // 全选（不能全部选中，留最小数量）
  const handleSelectAll = (checked: boolean) => {
    const checkedMap = {} as Record<number, IRowData>;
    if (checked) {
      props.originalNodeList.slice(0, props.originalNodeList.length - props.minHost).forEach((nodeItem) => {
        checkedMap[nodeItem.bk_host_id] = nodeItem;
      });
    }
    checkedNodeMap.value = checkedMap;
  };

  // 选中单行
  const handleRowClick = ({ row }: { row: TableRowData }) => {
    if (checkNodeDisable(row as IRowData).disabled) {
      return;
    }
    const selectMap = { ...checkedNodeMap.value };
    if (!selectMap[row.bk_host_id]) {
      selectMap[row.bk_host_id] = row as IRowData;
    } else {
      delete selectMap[row.bk_host_id];
    }
    checkedNodeMap.value = selectMap;
  };

  const handleSubmit = () => {
    const nextList = Object.values(checkedNodeMap.value);
    const currentHostIdSet = new Set(props.modelValue.map((item) => item.bk_host_id));
    const isSameSelection =
      nextList.length === currentHostIdSet.size && nextList.every((item) => currentHostIdSet.has(item.bk_host_id));
    // 未勾选或确认后选择不变时，不触发页面编辑标记
    if (!isSameSelection) {
      emits('change', nextList);
    }
    handleClose();
  };

  const handleClose = () => {
    isShow.value = false;
  };

  onMounted(() => {
    tableMaxHeight.value = window.innerHeight - 350;
  });
</script>
