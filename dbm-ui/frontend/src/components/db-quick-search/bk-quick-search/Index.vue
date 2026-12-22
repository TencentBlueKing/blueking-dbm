<template>
  <div
    ref="rootRef"
    class="bk-quick-search"
    :class="{
      'is-focused': isFocused,
      'is-error': Boolean(errorMessage),
    }">
    <div
      class="bk-quick-search-wrapper"
      @click="handleFocus">
      <div class="bk-quick-search-tag-box">
        <CalcRenderNum
          key="calcRenderNum"
          v-model="renderTagCount"
          :data="data"
          :focused="isFocused"
          :value-list="renderValueList" />
        <!-- 拆分出的标签 id 相同，用 id + 标签名区分 -->
        <template
          v-for="item in renderTagList"
          :key="`${item.id}#${item.name}`">
          <RenderValue
            :data="data"
            :edit-value="selectValueMap[item.id]"
            :value="item"
            @change="handleValueTagEditChange"
            @error="handleError"
            @remove="handleValueTagRemove" />
        </template>
        <TagFlod
          v-if="!isFocused"
          key="tagFold"
          :data="data"
          :render-tag-count="renderTagCount"
          :value-list="renderValueList" />
        <CreateArea
          v-if="(isFocused || isSelectedValueEmpty) && toBeSelectData.length > 0"
          key="createArea"
          :data="toBeSelectData"
          :default-start-select="isFocusedStartSelect"
          :placeholder="localPlaceholder"
          @change="handleChange"
          @error="handleError"
          @remove="handleRemove" />
      </div>
      <div
        v-if="localSelectValueList.length > 0 && clearable"
        class="bk-quick-search-clear-btn"
        @click="handleClear">
        <Icon name="close-circle-filled" />
      </div>
      <div
        v-if="errorMessage"
        class="bk-quick-search-error">
        {{ errorMessage }}
      </div>
    </div>
  </div>
</template>
<script lang="tsx">
  import _ from 'lodash';
  import { Icon } from 'tdesign-vue-next';
  import type { Component, InjectionKey } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { hideAll } from '@components/db-quick-search/bk-quick-search/hooks/useMenuPop';

  import CalcRenderNum from './components/CalcRenderNum.vue';
  import CreateArea from './components/create-area/Index.vue';
  import RenderValue from './components/render-value/Index.vue';
  import TagFlod from './components/TagFlod.vue';
  import { comType } from './constants';
  import { update as updateMenuPop } from './hooks/useMenuPop';
  import useOutSideClick from './hooks/useOutSideClick';

  export interface IValue {
    id: string | number;
    name: string;
    values: {
      label: string;
      value: string | number;
    }[];
  }

  export interface Props {
    changeTrigger?: 'blur' | 'change';
    clearable?: boolean;
    data: {
      component?: Component;
      default?: boolean;
      description?: string;
      // 配置后按分组拆成多个标签：返回取值所属分组的名称，标签名为「搜索项名称 › 分组名称」，
      // 返回空字符串的取值归入以搜索项名称命名的标签；不配置时整个搜索项展示为一个标签。
      // 拆分后点 × 只移除该标签的取值，点任意一个标签编辑时回填、提交的都是整个搜索项的取值
      getValueGroupName?: (value: IValue['values'][number]) => string;
      id: string;
      list?: {
        children?: {
          label: string;
          value: string | number;
        }[];
        label: string;
        value: string | number;
      }[];
      name: string;
      pasteParseMethod?: (value: string) => string[];
      placeholder?: string;
      props?: Record<string, unknown>;
      // 为 true 时组件初始化即执行一次 remoteMethod，结果缓存给值面板首次打开（无关键字）时使用
      remoteImmediate?: boolean;
      remoteMethod?: (params: { defaultValue?: string; keyword?: string }) => Promise<
        {
          children?: {
            label: string;
            value: string | number;
          }[];
          label: string;
          value: string | number;
        }[]
      >;
      remoteSearch?: boolean;
      showConfirmAndReset?: boolean;
      type?: `${comType}`;
      validator?: (value: string) => boolean | string;
    }[];
    pasteParseMethod?: (value: string) => string[];
    placeholder?: string;
  }

  export type Emits = (event: 'change', value: IValue[]) => void;

  export type RemoteImmediateRequest = ReturnType<NonNullable<Props['data'][number]['remoteMethod']>>;
  export interface RemoteImmediateEntry {
    remoteMethod: NonNullable<Props['data'][number]['remoteMethod']>;
    request: RemoteImmediateRequest;
  }

  export const BK_QUICK_SEARCH: InjectionKey<{
    // 按当前搜索项配置获取或创建远程预取请求
    getRemoteImmediateRequest: (item: Props['data'][number]) => RemoteImmediateRequest | undefined;
    isFocused: boolean;
    pasteParseMethod: NonNullable<Props['pasteParseMethod']>;
    // 配置了 remoteImmediate 的搜索项 id 与初始化请求、对应 remoteMethod 的映射
    remoteImmediateListMap: Map<string, RemoteImmediateEntry>;
  }> = Symbol.for('bk-quick-search');
</script>
<script setup lang="tsx">
  const props = withDefaults(defineProps<Props>(), {
    changeTrigger: 'change',
    clearable: true,
    pasteParseMethod: (text: string) =>
      _.uniq(_.filter(text.split(/[ \r\n\t,，;；|｜]/g), (item) => Boolean(_.trim(item)))),
    placeholder: '',
  });

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<IValue[]>({
    default: () => [],
  });

  const { t } = useI18n();

  const rootRef = ref<HTMLElement>();
  const isFocused = ref(false);
  // 获得焦点时是否开始选择。如果是点击已选择的 tag 进入编辑状态获得焦点，则不开始选择
  const isFocusedStartSelect = ref(false);
  const errorMessage = ref('');
  const renderTagCount = ref(0);
  const localSelectValueList = shallowRef<IValue[]>([]);
  // markRaw 避免被 provide 的 reactive 包装成响应式 Map
  const remoteImmediateListMap = markRaw(new Map<string, RemoteImmediateEntry>());

  const getRemoteImmediateRequest = (item: Props['data'][number]): RemoteImmediateRequest | undefined => {
    if (!item.remoteImmediate || !_.isFunction(item.remoteMethod)) {
      return undefined;
    }
    const remoteMethod = item.remoteMethod;
    const cachedEntry = remoteImmediateListMap.get(item.id);
    if (cachedEntry?.remoteMethod === remoteMethod) {
      return cachedEntry.request;
    }

    const request: RemoteImmediateRequest = Promise.resolve().then(() => remoteMethod({ keyword: '' }));
    const entry: RemoteImmediateEntry = {
      remoteMethod,
      request,
    };
    remoteImmediateListMap.set(item.id, entry);
    // 请求失败时移除缓存，下次获取或打开值面板时重新请求
    request.catch(() => {
      if (remoteImmediateListMap.get(item.id) === entry) {
        remoteImmediateListMap.delete(item.id);
      }
    });
    return request;
  };

  const isSelectedValueEmpty = computed(() => localSelectValueList.value.length < 1);

  // 外部没有配置 placeholder 时，用全量搜索项名称拼一份默认提示
  const localPlaceholder = computed(
    () => props.placeholder || t('请输入或选择 n', { n: props.data.map((item) => item.name).join('、') }),
  );

  const toBeSelectData = computed(() => {
    const selectedIdMap = localSelectValueList.value.reduce(
      (result, item) =>
        Object.assign(result, {
          [item.id]: true,
        }),
      {} as Record<string, boolean>,
    );

    return _.filter(props.data, (item) => !selectedIdMap[item.id]);
  });

  // 配置了 getValueGroupName 的搜索项按分组拆成多个标签
  const renderValueList = computed(() =>
    localSelectValueList.value.reduce<IValue[]>((result, item) => {
      const getValueGroupName = _.find(props.data, (config) => config.id === item.id)?.getValueGroupName;
      // 没有取值时仍保留一个标签，否则搜索项被占用却看不到
      if (!getValueGroupName || item.values.length < 1) {
        result.push(item);
        return result;
      }
      Object.entries(_.groupBy(item.values, getValueGroupName)).forEach(([groupName, values]) => {
        result.push({
          ...item,
          name: groupName ? `${item.name} › ${groupName}` : item.name,
          values,
        });
      });
      return result;
    }, []),
  );

  const renderTagList = computed(() => {
    if (renderTagCount.value < 0 || isFocused.value) {
      return renderValueList.value;
    }
    return renderValueList.value.slice(0, renderTagCount.value);
  });

  // 搜索项 id 与整个搜索项取值的映射，拆分出的标签编辑时回填、提交整个搜索项的取值
  const selectValueMap = computed(() => _.keyBy(localSelectValueList.value, 'id'));

  let lastSelectValueListMemo: IValue[] = [];
  const triggerChange = () => {
    if (lastSelectValueListMemo.length < 1 && localSelectValueList.value.length < 1) {
      return;
    }
    lastSelectValueListMemo = localSelectValueList.value;
    modelValue.value = [...localSelectValueList.value];
    emits('change', [...localSelectValueList.value]);
  };

  useOutSideClick(() => {
    if (!isFocused.value) {
      return;
    }
    isFocused.value = false;
    isFocusedStartSelect.value = false;
    errorMessage.value = '';
    hideAll();
    if (props.changeTrigger === 'blur') {
      triggerChange();
    }
  }, rootRef);

  provide(
    BK_QUICK_SEARCH,
    reactive({
      getRemoteImmediateRequest,
      isFocused,
      pasteParseMethod: props.pasteParseMethod,
      remoteImmediateListMap,
    }),
  );

  // 搜索项配置可能异步生成或在参数变化后重建，remoteMethod 变化时重新预取
  watch(
    () => props.data,
    () => {
      props.data.forEach((item) => {
        getRemoteImmediateRequest(item);
      });
    },
    {
      immediate: true,
    },
  );

  watch(
    modelValue,
    () => {
      localSelectValueList.value = [...modelValue.value];
      lastSelectValueListMemo = localSelectValueList.value;
    },
    {
      immediate: true,
    },
  );

  const changeEventTriggerWithChange = () => {
    if (props.changeTrigger !== 'change') {
      return;
    }
    triggerChange();
  };

  const handleFocus = (event: Event) => {
    event.stopPropagation();
    // 避免逻辑重复触发
    if (isFocused.value) {
      return;
    }
    isFocused.value = true;
    const eventPath = event.composedPath() as HTMLElement[];
    for (const target of eventPath) {
      // 如果点击的元素是已选择的 tag，则不开始选择
      // 已选择的 tag 的 role 属性为 search-value
      if (target.getAttribute?.('role') === 'search-value') {
        isFocusedStartSelect.value = false;
        return;
      }
    }
    isFocusedStartSelect.value = true;
  };

  // 移除标签对应的取值：拆分出的标签只移除本标签的取值，取值全部移除后整个搜索项一起移除
  const removeRenderValue = (renderValue: IValue) => {
    const removeValueSet = new Set(renderValue.values.map((valueItem) => valueItem.value));
    localSelectValueList.value = localSelectValueList.value.reduce<IValue[]>((result, item) => {
      if (item.id !== renderValue.id) {
        result.push(item);
        return result;
      }
      const values = item.values.filter((valueItem) => !removeValueSet.has(valueItem.value));
      if (values.length > 0) {
        result.push({
          ...item,
          values,
        });
      }
      return result;
    }, []);
  };

  // 编辑结果覆盖整个搜索项的取值，重新拆分后各标签按新取值展示
  const handleValueTagEditChange = (payload: IValue) => {
    localSelectValueList.value = localSelectValueList.value.map((item) => (item.id === payload.id ? payload : item));
    changeEventTriggerWithChange();
  };

  const handleValueTagRemove = (renderValue: IValue) => {
    removeRenderValue(renderValue);
    changeEventTriggerWithChange();
    updateMenuPop();
  };

  const handleChange = (value: IValue) => {
    const lastSelectValueList = [...localSelectValueList.value];
    _.remove(lastSelectValueList, (item) => item.id === value.id);
    lastSelectValueList.push(value);
    localSelectValueList.value = lastSelectValueList;
    changeEventTriggerWithChange();
  };

  const handleRemove = () => {
    if (renderValueList.value.length < 1) {
      return;
    }
    // 退格删除最后一个标签
    removeRenderValue(renderValueList.value[renderValueList.value.length - 1]);
    changeEventTriggerWithChange();
  };
  const handleClear = () => {
    localSelectValueList.value = [];
    changeEventTriggerWithChange();
    updateMenuPop();
  };

  const handleError = (value: string) => {
    errorMessage.value = value;
  };
</script>
<style lang="less">
  .bk-quick-search {
    position: relative;
    z-index: 9;
    height: 32px;
    font-size: 12px;

    &.is-focused {
      .bk-quick-search-wrapper {
        border-color: #3a84ff;
      }

      .bk-quick-search-tag-box {
        height: auto;
        flex-wrap: wrap;
      }
    }
  }

  .bk-quick-search-wrapper {
    position: absolute;
    top: 0;
    right: 0;
    left: 0;
    color: #63656e;
    background: #fff;
    border: 1px solid #c4c6cc;
    border-radius: 2px;
  }

  .bk-quick-search-tag-box {
    display: flex;
    height: 30px;
    max-width: calc(100% - 24px);
    min-height: 30px;
    padding: 0 8px;
    padding-bottom: 4px;
    overflow: hidden;
    box-sizing: border-box;
    transition: border 0.2s linear;
    align-items: flex-start;
  }

  .bk-quick-search-error {
    display: flex;
    padding: 3px 8px;
    font-size: 12px;
    line-height: 16px;
    color: #ea3636;
    align-items: center;
    background: #fff;
  }

  .bk-quick-search-clear-btn {
    position: absolute;
    top: 0;
    right: 0;
    display: flex;
    width: 32px;
    height: 32px;
    font-size: 14px;
    color: #c4c6cc;
    cursor: pointer;
    justify-content: center;
    align-items: center;

    &:hover {
      color: #979ba5;
    }
  }

  [data-tippy-root] .tippy-box[data-theme~='bk-quick-search-panel-theme'] {
    .tippy-content {
      padding: 0;
    }
  }
</style>
