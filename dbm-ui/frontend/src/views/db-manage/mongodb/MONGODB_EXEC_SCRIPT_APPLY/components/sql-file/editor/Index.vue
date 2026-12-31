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
  <div
    ref="rootRef"
    class="sql-execute-editor">
    <div class="editor-layout-header">
      <span>{{ title }}</span>
      <div class="editro-action-box">
        <DbIcon
          type="arrow-down"
          @click="handleDownload" />
        <DbIcon
          v-if="isFullscreen"
          type="un-full-screen"
          @click="handleExitFullScreen" />
        <DbIcon
          v-else
          type="full-screen"
          @click="handleFullScreen" />
      </div>
    </div>
    <BkResizeLayout
      :border="false"
      class="resize-wrapper"
      :class="{
        'resize-disabled': isMessageListFolded,
      }"
      :disabled="isMessageListFolded"
      :initial-divide="resizeLayoutInitialDivide"
      :max="300"
      :min="48"
      placement="bottom">
      <template #main>
        <div
          ref="editorRef"
          style="height: 100%" />
      </template>
      <template #aside>
        <RenderMessageList
          v-model="isMessageListFolded"
          class="editor-error"
          :data="messageList" />
      </template>
    </BkResizeLayout>
  </div>
</template>
<script setup lang="ts">
  import * as monaco from 'monaco-editor';
  import screenfull from 'screenfull';

  import RenderMessageList, { type IMessageList } from './MessageList.vue';

  interface Props {
    messageList: IMessageList;
    readonly?: boolean;
    title: string;
  }

  interface Emits {
    (e: 'change', value: string): void;
    (e: 'validate', isPass: boolean): void;
  }

  const props = withDefaults(defineProps<Props>(), {
    messageList: () => [],
    readonly: false,
    syntaxChecking: false,
  });

  const emits = defineEmits<Emits>();

  const modelValue = defineModel<string>({
    default: '',
  });

  const rootRef = ref();
  const editorRef = ref();
  const isFullscreen = ref(false);
  const resizeLayoutInitialDivide = ref(48);
  const isMessageListFolded = ref(true);

  let editor: monaco.editor.IStandaloneCodeEditor;

  watch(modelValue, () => {
    if (modelValue.value !== editor.getValue()) {
      editor.setValue(modelValue.value);
      isMessageListFolded.value = true;
    }
  });

  watch(isMessageListFolded, () => {
    if (isMessageListFolded.value) {
      resizeLayoutInitialDivide.value = 48;
      return;
    }
    resizeLayoutInitialDivide.value = Math.min(24 + props.messageList.length * 24, 200);
  });

  const handleToggleScreenfull = () => {
    if (screenfull.isFullscreen) {
      isFullscreen.value = true;
    } else {
      isFullscreen.value = false;
    }
    editor.layout();
  };

  const handleReize = () => {
    editor.layout();
  };

  const handleDownload = () => {
    const link = document.createElement('a');
    link.download = `${props.title.replace(/\s/g, '')}.js`;
    link.style.display = 'none';
    // 字符内容转变成blob地址
    const blob = new Blob([modelValue.value], { type: 'js' });
    link.href = URL.createObjectURL(blob);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const handleFullScreen = () => {
    screenfull.toggle(rootRef.value);
  };

  const handleExitFullScreen = () => {
    screenfull.toggle(rootRef.value);
  };

  onMounted(() => {
    editor = monaco.editor.create(editorRef.value, {
      automaticLayout: true,
      language: 'javascript',
      minimap: {
        enabled: false,
      },
      readOnly: props.readonly,
      scrollbar: {
        alwaysConsumeMouseWheel: false,
      },
      theme: 'vs-dark',
      wordWrap: 'on',
    });
    editor.onDidChangeModelContent(() => {
      const value = editor.getValue();
      // 监听外部 modelValue 同步时 setValue 也会触发该事件，值一致时不视为用户编辑
      if (value === modelValue.value) {
        return;
      }
      modelValue.value = value;
      emits('change', value);

      // const currentModel = editor.getModel();
      // if (currentModel) {
      //   monaco.editor.onDidChangeMarkers((uris) => {
      //     uris.forEach((resource) => {
      //       // 确保是当前编辑器的模型
      //       if (resource.toString() === currentModel.uri.toString()) {
      //         const markers = monaco.editor.getModelMarkers({
      //           resource: resource,
      //         });

      //         // 分类显示错误和警告
      //         const errors = markers.filter((m) => m.severity === monaco.MarkerSeverity.Error);
      //         const warnings = markers.filter((m) => m.severity === monaco.MarkerSeverity.Warning);
      //         emits('validate', errors.length === 0 && warnings.length === 0);
      //       }
      //     });
      //   });
      // }
    });
    screenfull.on('change', handleToggleScreenfull);
    window.addEventListener('resize', handleReize);
  });

  onBeforeUnmount(() => {
    editor.dispose();
    screenfull.off('change', handleToggleScreenfull);
    window.removeEventListener('resize', handleReize);
  });
</script>
<style lang="less" scoped>
  .sql-execute-editor {
    position: relative;
    z-index: 0;
    flex: 1;
    height: 500px;

    .editor-layout-header {
      display: flex;
      align-items: center;
      height: 40px;
      padding-right: 16px;
      padding-left: 25px;
      font-size: 14px;
      color: #c4c6cc;
      background: #2e2e2e;

      .editro-action-box {
        margin-left: auto;
        color: #979ba5;

        & > * {
          margin-left: 12px;
          cursor: pointer;
        }
      }
    }

    .resize-wrapper {
      height: 460px;
      background: #212121;

      &.resize-disabled {
        :deep(.bk-resize-layout-aside) {
          &::after {
            display: none;
          }
        }
      }
    }

    .editor-error {
      position: absolute;
      inset: 0;
    }

    :deep(.bk-resize-layout) {
      .bk-resize-layout-aside {
        border-top: none;
      }
    }
  }
</style>
