<template>
  <div
    v-if="!props.row.isChild"
    class="targets-display">
    <span>{{ t('业务下全部对象') }}</span>
  </div>
  <div
    v-else-if="segments.length === 0"
    class="targets-display">
    <span>--</span>
  </div>
  <TextOverflowLayout
    v-else
    class="targets-display">
    <template #prepend>
      <DbTag
        class="target-mode-tag"
        size="small">
        {{ modeText }}
      </DbTag>
    </template>
    <span class="target-condition-text">
      <span
        v-for="(segment, index) in segments"
        :key="index"
        :class="{ 'invalid-value': segment.invalid }">
        {{ segment.text }}
      </span>
    </span>
    <template #append>
      <DbTag
        v-if="statusText"
        v-bk-tooltips="{ content: statusTooltip }"
        class="condition-status-tag"
        size="small"
        theme="danger">
        {{ statusText }}
      </DbTag>
    </template>
  </TextOverflowLayout>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import MonitorPolicyModel from '@services/model/monitor/monitor-policy';

  import { MonitorTargetLevel } from '@common/const';

  import TextOverflowLayout from '@components/text-overflow-layout/Index.vue';

  interface Props {
    row: MonitorPolicyModel;
  }

  interface Segment {
    invalid?: boolean;
    text: string;
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const commonOptions = [
    { id: 'eq', name: 'in' },
    { id: 'neq', name: 'not in' },
    { id: 'include', name: 'like' },
    { id: 'exclude', name: 'not like' },
    { id: 'reg', name: 'regex' },
    { id: 'nreg', name: 'nregex' },
  ];
  const promqlOptions = [
    { id: '=', name: 'in' },
    { id: '!=', name: 'not in' },
    { id: '=~', name: 'like' },
    { id: '!~', name: 'not like' },
  ];
  const optionMap = Object.fromEntries(commonOptions.concat(promqlOptions).map((item) => [item.id, item.name]));

  const isTagMode = computed(() => props.row.config_mode === MonitorPolicyModel.TargetMode.TAG);

  const modeText = computed(() => (isTagMode.value ? t('按集群标签') : t('按对象条件')));

  const escapeRegExp = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

  const splitByInvalidValues = (text: string, invalidValues: string[]): Segment[] => {
    if (invalidValues.length === 0) {
      return [{ text }];
    }
    const pattern = new RegExp(`(${invalidValues.map(escapeRegExp).join('|')})`);
    return text
      .split(pattern)
      .filter(Boolean)
      .map((part) => ({ invalid: invalidValues.includes(part), text: part }));
  };

  const objectSegments = computed<Segment[]>(() => {
    const targetItems = props.row.targets
      .filter((item) => item.level === MonitorTargetLevel.CLUSTER)
      .map((item) => item.rule);
    const customItems = props.row.custom_conditions.map((item) => ({
      key: item.key,
      method: item.method,
      value: item.value,
    }));
    const conditions = targetItems
      .concat(customItems)
      .filter((item) => item.value.length > 0)
      .map((item) => `${item.key} ${optionMap[item.method]} ${item.value.join(',')}`);
    return conditions.map((text, index) => ({
      text: `${index > 0 ? '；' : ''}${text}`,
    }));
  });

  const legacyTagSegments = computed<Segment[]>(() => {
    const condition = props.row.tag_conditions[0];
    if (!condition) {
      return [];
    }
    if (condition.match_type === 'exists') {
      return [{ text: `${condition.key}: ${t('任意值')}` }];
    }
    const separator = condition.values.length > 1 ? ' in ' : ': ';
    return [
      { text: `${condition.key}${separator}` },
      ...condition.values.map((value, index) => ({
        invalid:
          props.row.tagInvalidState === 'invalid' ||
          (props.row.tagInvalidState === 'partial' && props.row.invalidTagValues.includes(value)),
        text: `${value}${index < condition.values.length - 1 ? ', ' : ''}`,
      })),
    ];
  });

  const segments = computed<Segment[]>(() => {
    const summaryText = props.row.target_summary.join('，');
    if (summaryText) {
      if (props.row.tagInvalidState === 'invalid' && isTagMode.value) {
        return [{ invalid: true, text: summaryText }];
      }
      if (props.row.tagInvalidState === 'partial' && isTagMode.value) {
        return splitByInvalidValues(summaryText, props.row.invalidTagValues);
      }
      return [{ text: summaryText }];
    }
    return isTagMode.value ? legacyTagSegments.value : objectSegments.value;
  });

  const statusText = computed(() => {
    if (!isTagMode.value) {
      return '';
    }
    if (props.row.tagInvalidState === 'partial') {
      return t('部分失效');
    }
    if (props.row.tagInvalidState === 'invalid') {
      return t('已失效');
    }
    return '';
  });

  const statusTooltip = computed(() => {
    if (props.row.tagInvalidState === 'partial') {
      return t('部分标签值已被删除');
    }
    return props.row.invalidTagReason === 'key' ? t('该标签已被删除') : t('标签值均已被删除');
  });
</script>

<style lang="less" scoped>
  .targets-display {
    gap: 4px;
    min-width: 0;

    .target-mode-tag,
    .condition-status-tag {
      flex-shrink: 0;
    }

    .target-condition-text {
      font-size: 12px;
      color: #63656e;
      white-space: nowrap;

      > span {
        display: inline !important;
        width: auto !important;
      }

      .invalid-value {
        color: #c4c6cc;
        text-decoration: line-through;
      }
    }
  }
</style>
