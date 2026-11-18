<template>
  <BkQuickSearch
    v-bind="inheritProps"
    v-model="defaultValue"
    clearable
    @change="handleChange" />
</template>
<script setup lang="ts">
  import _ from 'lodash';

  import BkQuickSearch, {
    type IValue,
    type Props as QuickSearchProps,
  } from '@components/db-quick-search/bk-quick-search/Index.vue';

  const props = defineProps<
    {
      parseUrl?: boolean;
    } & QuickSearchProps
  >();

  const emits = defineEmits<(e: 'change', value: Record<string, string>, payload: IValue[]) => void>();

  const modelValue = defineModel<Record<string, string>>({});

  const route = useRoute();

  const defaultValue = shallowRef<IValue[]>([]);

  const inheritProps = computed(() => _.omit(props, 'parseUrl'));

  const parseCascaderValues = (item: IValue) => {
    const parseValue = (value: string) => {
      // important: 优化分割符
      const splitCode = '#';
      if (value.includes(splitCode)) {
        return value.split(splitCode) as [string, string];
      }
      return [item.id, value] as [string, string];
    };

    const keyValueMap: Record<string, string[]> = {};
    item.values.forEach((valueItem) => {
      const [key, value] = parseValue(`${valueItem.value}`);
      if (!keyValueMap[key]) {
        keyValueMap[key] = [];
      }
      keyValueMap[key].push(value);
    });
    return Object.entries(keyValueMap).reduce(
      (result, [key, value]) => {
        return Object.assign(result, {
          [key]: value.join(','),
        });
      },
      {} as Record<string, string>,
    );
  };

  const formatResult = (data: IValue[]) => {
    return data.reduce<Record<string, string>>((result, item) => {
      // 搜索项配置可能已经被外部移除，此时按默认方式透传值，保证搜索条件不丢失
      const configType = _.find(props.data, (config) => config.id === item.id)?.type;
      if ((configType === 'date-range' || configType === 'datetime-range') && item.values.length > 1) {
        Object.assign(result, {
          [`${item.id}__gte`]: item.values[0]!.value,
          [`${item.id}__lte`]: item.values[1]!.value,
          [`${item.id}`]: `${item.values[0]!.value},${item.values[1]!.value}`,
        });
      } else if (configType === 'cascader' || configType === 'multiple-cascader') {
        Object.assign(result, {
          [item.id]: item.values.map((value) => value.value).join(','),
          ...parseCascaderValues(item),
        });
      } else {
        Object.assign(result, {
          [item.id]: item.values.map((value) => value.value).join(','),
        });
      }

      return result;
    }, {});
  };

  if (props.parseUrl) {
    const routeQuery = route.query;

    const urlCache = props.data.reduce((result, configItem) => {
      if (routeQuery[`${configItem.id}__gte`] && routeQuery[`${configItem.id}__lte`]) {
        Object.assign(result, {
          [`${configItem.id}__gte`]: routeQuery[`${configItem.id}__gte`],
          [`${configItem.id}__lte`]: routeQuery[`${configItem.id}__lte`],
        });
      }
      if (routeQuery[configItem.id]) {
        const realValue = _.filter((routeQuery[configItem.id] as string)!.split(','), (item) => Boolean(_.trim(item)));
        if (realValue.length > 0) {
          Object.assign(result, {
            [configItem.id]: routeQuery[configItem.id],
          });
        }
      }
      return result;
    }, {});
    if (Object.keys(urlCache).length > 0) {
      modelValue.value = urlCache;
    }
  }

  // 记录最近一次向外输出的值，用于识别组件自身的回写，避免和外部赋值互相覆盖
  let lastOutputValue: Record<string, string> | undefined;
  // 回显请求序号，只接受最后一次回显的结果，避免先发的慢请求覆盖新值
  let latestEchoId = 0;
  const handleModelValueChange = _.throttle(
    () => {
      const latestValue = modelValue.value;
      if (!latestValue) {
        return;
      }
      if (lastOutputValue && _.isEqual(latestValue, lastOutputValue)) {
        return;
      }

      latestEchoId = latestEchoId + 1;
      const currentEchoId = latestEchoId;

      const taskQueue = props.data.map((searchItemConfig) => {
        // 解析时间
        if (
          latestValue[searchItemConfig.id] &&
          (searchItemConfig.type === 'date-range' || searchItemConfig.type === 'datetime-range')
        ) {
          const [startTime, endTime] = latestValue[searchItemConfig.id]!.split(',');
          return Promise.resolve().then(() => {
            return {
              id: searchItemConfig.id,
              name: searchItemConfig.name,
              values: [
                {
                  label: startTime,
                  value: startTime,
                },
                {
                  label: endTime,
                  value: endTime,
                },
              ],
            };
          });
        }
        // 不支持的 key
        if (!latestValue[searchItemConfig.id]) {
          return Promise.resolve(null);
        }
        // 备选
        return (
          Promise.resolve()
            .then(() => {
              // 备选数据来源
              if (_.isFunction(searchItemConfig.remoteMethod)) {
                return searchItemConfig.remoteMethod({ defaultValue: latestValue[searchItemConfig.id] });
              }
              if (_.isArray(searchItemConfig.list)) {
                return searchItemConfig.list;
              }
              return [];
            })
            // 候选项拉取失败时退化成空候选（label 回退为原始值），避免整次回显被中断导致首屏不搜索
            .catch(() => [])
            .then((data) => {
              // 备选数据结构
              // 级联
              if (
                data.length > 0 &&
                (searchItemConfig.type === 'cascader' || searchItemConfig.type === 'multiple-cascader')
              ) {
                const result: { label: string; value: string | number }[] = [];
                data.forEach((parentItem) => {
                  result.push({
                    label: parentItem.label,
                    value: parentItem.value,
                  });
                  (parentItem.children || []).forEach((childItem) => {
                    result.push({
                      label: searchItemConfig.props?.showAllLevels
                        ? `${parentItem.label}/${childItem.label}`
                        : childItem.label,
                      value: childItem.value,
                    });
                  });
                });
                return result;
              }
              return data;
            })
            .then((data) => {
              // 备选数据 value: label 映射
              return data.reduce<Record<string, string>>((result, item) => {
                return Object.assign(result, {
                  [`${item.value}`]: item.label,
                });
              }, {});
            })
            .then((data) => {
              // 数据回填
              return {
                id: searchItemConfig.id,
                name: searchItemConfig.name,
                values: _.filter(String(latestValue[searchItemConfig.id]).split(','), (item) =>
                  Boolean(_.trim(item)),
                ).map((text) => ({
                  label: data[text] ? data[text] : text,
                  value: text,
                })),
              };
            })
        );
      });
      Promise.all(taskQueue).then((data) => {
        if (currentEchoId !== latestEchoId) {
          return;
        }
        defaultValue.value = _.filter(data, (item) => Boolean(item)) as IValue[];
        handleChange(defaultValue.value);
      });
    },
    60,
    {
      leading: false,
      trailing: true,
    },
  );

  // 外部可能就地修改筛选对象，需要深度监听才能回显
  watch(modelValue, handleModelValueChange, {
    deep: true,
    immediate: true,
  });

  onBeforeUnmount(() => {
    handleModelValueChange.cancel();
  });

  const handleChange = (value: IValue[]) => {
    console.log('from hcagnge = ', value);
    const result = formatResult(value);

    // 已有新的输出，作废还未返回的回显
    latestEchoId = latestEchoId + 1;
    // 存副本：result 会成为外部 v-model 的原始对象，外部就地修改时不能连带改掉这里的记录
    lastOutputValue = { ...result };
    // 值未变时不回写，避免触发外部 deep watch 造成重复请求
    if (!_.isEqual(result, modelValue.value)) {
      modelValue.value = result;
    }
    emits('change', result, value);
  };
</script>
