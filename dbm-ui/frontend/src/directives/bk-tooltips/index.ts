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

import tippy, { type Instance, type Placement, type Props, type ReferenceElement } from 'tippy.js';
import type { DirectiveBinding, ObjectDirective } from 'vue';

import './index.css';

interface TooltipsOptions {
  /** 是否展示箭头 */
  arrow: boolean;
  /** 提示内容，\n 会渲染为换行；传函数则在创建实例与每次触发时求值，内容为空时不展示 */
  content: string | (() => string);
  /** 展示延时，单位 ms */
  delay: number;
  /** 是否禁用 */
  disabled: boolean;
  /** 与目标元素的间距 */
  distance: number;
  /** 追加到弹层根节点的自定义类名 */
  extCls: string;
  /** 不在挂载时创建实例，首次触发时才创建并立即展示，用于内容需要按需计算的场景 */
  lazy: boolean;
  onHide: () => void;
  onShow: () => void;
  placement: Placement;
  /** 初始化后立即展示 */
  showOnInit: boolean;
  theme: string;
  trigger: 'click' | 'hover';
}

type TooltipsValue = Partial<TooltipsOptions> | string;

interface ElementState {
  /** 最近一次写入实例的内容 */
  content: string;
  /** 最近一次解析出的入参 */
  options: TooltipsOptions;
  triggerHandler: (() => void) | null;
  triggerType: 'click' | 'mouseenter' | null;
}

const PLACEMENTS: string[] = [
  'auto',
  'auto-start',
  'auto-end',
  'top',
  'top-start',
  'top-end',
  'bottom',
  'bottom-start',
  'bottom-end',
  'right',
  'right-start',
  'right-end',
  'left',
  'left-start',
  'left-end',
];

const DEFAULT_OPTIONS: TooltipsOptions = {
  arrow: true,
  content: '',
  delay: 500,
  disabled: false,
  distance: 8,
  extCls: '',
  lazy: false,
  onHide: () => {},
  onShow: () => {},
  placement: 'top',
  showOnInit: false,
  theme: 'dark',
  trigger: 'hover',
};

const stateMap = new WeakMap<HTMLElement, ElementState>();

/**
 * 解析指令入参，支持 v-bk-tooltips="'文案'"、v-bk-tooltips="{ ... }" 与 v-bk-tooltips.right 修饰符
 */
function resolveOptions(binding: DirectiveBinding<TooltipsValue>): TooltipsOptions {
  const options = { ...DEFAULT_OPTIONS };

  const modifierPlacement = Object.keys(binding.modifiers).find((key) => PLACEMENTS.includes(key));
  if (modifierPlacement) {
    options.placement = modifierPlacement as Placement;
  }

  if (typeof binding.value === 'object' && binding.value !== null) {
    Object.assign(options, binding.value);
  } else {
    options.content = binding.value ?? '';
  }

  return options;
}

function resolveContent(options: TooltipsOptions): string {
  const { content } = options;
  return typeof content === 'function' ? content() : (content ?? '');
}

function toTippyProps(options: TooltipsOptions, content: string): Partial<Props> {
  return {
    allowHTML: false,
    // 指定 document.body 可避免 tippy 在 interactive 模式下的无障碍告警
    appendTo: () => document.body,
    arrow: options.arrow,
    content,
    // 移出目标元素后延时隐藏，便于鼠标移入弹层
    delay: [options.delay, 100],
    hideOnClick: options.trigger === 'click',
    interactive: true,
    // 置空以清除 tippy 写在气泡节点上的行内 max-width，宽度交由样式控制（extCls 才能生效）
    maxWidth: '',
    offset: [0, options.distance],
    onHide: () => {
      options.onHide();
    },
    onShow: () => {
      options.onShow();
    },
    placement: options.placement,
    theme: options.theme === 'light' ? 'dbm-tooltips dbm-tooltips-light' : 'dbm-tooltips',
    trigger: options.trigger === 'click' ? 'click' : 'mouseenter',
  };
}

/**
 * extCls 需同时挂到定位根节点与气泡节点：z-index 作用于根节点，宽度、换行等样式作用于气泡节点
 */
function syncExtCls(instance: Instance, extCls: string) {
  const { popper } = instance;
  const staleCls = popper.getAttribute('data-ext-cls') ?? '';
  if (staleCls === extCls) {
    return;
  }

  const staleList = staleCls.split(' ').filter(Boolean);
  const nextList = extCls.split(' ').filter(Boolean);
  const classLists = [popper.classList];
  if (popper.firstElementChild) {
    classLists.push(popper.firstElementChild.classList);
  }

  classLists.forEach((classList) => {
    if (staleList.length > 0) {
      classList.remove(...staleList);
    }
    if (nextList.length > 0) {
      classList.add(...nextList);
    }
  });

  popper.setAttribute('data-ext-cls', extCls);
}

// eslint-disable-next-line no-underscore-dangle
const getInstance = (el: HTMLElement) => (el as ReferenceElement)._tippy;

/** 入参是否变化，disabled 与 content 单独处理 */
function hasPropsChanged(prev: TooltipsOptions, next: TooltipsOptions) {
  return (
    prev.arrow !== next.arrow ||
    prev.delay !== next.delay ||
    prev.distance !== next.distance ||
    prev.extCls !== next.extCls ||
    prev.lazy !== next.lazy ||
    prev.onHide !== next.onHide ||
    prev.onShow !== next.onShow ||
    prev.placement !== next.placement ||
    prev.showOnInit !== next.showOnInit ||
    prev.theme !== next.theme ||
    prev.trigger !== next.trigger
  );
}

/** 禁用或按需创建时不建实例，实例推迟到第一次触发 */
function shouldCreateInstance(options: TooltipsOptions) {
  return options.showOnInit || (!options.disabled && !options.lazy);
}

function createInstance(el: HTMLElement, state: ElementState, showOnCreate: boolean) {
  const { options } = state;
  const instance = tippy(el, {
    ...toTippyProps(options, state.content),
    showOnCreate,
  });

  syncExtCls(instance, options.extCls);

  if (options.disabled) {
    instance.disable();
  }
}

/**
 * 首次触发时才建实例并立即展示，之后每次触发前刷新内容；
 * 内容为空（如未溢出）时不建实例、不展示，实例已存在则禁用，等内容恢复再启用
 */
function handleTrigger(el: HTMLElement) {
  const state = stateMap.get(el);
  if (!state) {
    return;
  }

  const { options } = state;
  if (options.disabled) {
    return;
  }

  const content = resolveContent(options);
  const instance = getInstance(el);

  if (!instance) {
    if (!content) {
      return;
    }
    state.content = content;
    createInstance(el, state, true);
    return;
  }

  if (!content) {
    instance.hide();
    instance.disable();
    return;
  }

  instance.enable();
  if (content !== state.content) {
    state.content = content;
    instance.setContent(content);
  }
}

function syncTriggerListener(el: HTMLElement) {
  const state = stateMap.get(el);
  if (!state) {
    return;
  }

  const type = state.options.trigger === 'click' ? 'click' : 'mouseenter';
  if (state.triggerType === type) {
    return;
  }

  if (state.triggerHandler && state.triggerType) {
    el.removeEventListener(state.triggerType, state.triggerHandler);
  }

  const handler = () => handleTrigger(el);
  el.addEventListener(type, handler);
  state.triggerHandler = handler;
  state.triggerType = type;
}

export default {
  beforeUnmount(el) {
    const state = stateMap.get(el);
    if (state) {
      if (state.triggerHandler && state.triggerType) {
        el.removeEventListener(state.triggerType, state.triggerHandler);
      }
      stateMap.delete(el);
    }

    getInstance(el)?.destroy();
  },
  mounted(el, binding) {
    const options = resolveOptions(binding);
    const state: ElementState = {
      content: '',
      options,
      triggerHandler: null,
      triggerType: null,
    };
    stateMap.set(el, state);

    // 监听器先于 tippy 自身注册，保证按需创建时能立刻展示、已存在实例时先刷新内容
    syncTriggerListener(el);

    if (shouldCreateInstance(options)) {
      state.content = resolveContent(options);
      createInstance(el, state, options.showOnInit);
    }
  },
  updated(el, binding) {
    const state = stateMap.get(el);
    if (!state) {
      return;
    }

    const prevOptions = state.options;
    const options = resolveOptions(binding);
    state.options = options;
    syncTriggerListener(el);

    const instance = getInstance(el);
    if (!instance) {
      if (shouldCreateInstance(options)) {
        state.content = resolveContent(options);
        createInstance(el, state, options.showOnInit);
      }
      return;
    }

    // 函数内容由触发监听器刷新，这里只在静态内容变化时更新
    const content = typeof options.content === 'function' ? state.content : options.content;
    if (hasPropsChanged(prevOptions, options) || content !== state.content) {
      state.content = content;
      instance.setProps(toTippyProps(options, content));
      syncExtCls(instance, options.extCls);
    }

    if (options.disabled) {
      instance.disable();
    } else {
      instance.enable();
    }
  },
} as ObjectDirective<HTMLElement, TooltipsValue>;
