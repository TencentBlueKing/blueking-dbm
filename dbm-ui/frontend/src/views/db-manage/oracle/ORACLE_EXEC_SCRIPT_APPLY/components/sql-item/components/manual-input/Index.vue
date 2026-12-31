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
  <BkResizeLayout
    :border="false"
    class="oracle-sql-execute-file-manual-input"
    :initial-divide="300"
    :min="240">
    <template #aside>
      <RenderFileList
        v-model="selectFileName"
        v-model:filename-list="uploadFileNameList"
        :file-data="uploadFileDataMap"
        @after-sort="handleFileSortChange"
        @remove="handleRemoveFile">
        <div
          key="upload"
          class="create-file-btn mr-4"
          @click="handleCreateFile">
          <DbIcon type="add" />
          {{ t('点击添加') }}
        </div>
      </RenderFileList>
    </template>
    <template #main>
      <BkLoading
        v-if="uploadFileNameList.length > 0"
        :loading="isContentLoading"
        style="position: relative; height: 100%">
        <template v-if="selectFileData">
          <Editor
            :key="selectFileName"
            v-model="selectFileData.content"
            :message-list="selectFileData.messageList"
            :title="selectFileName"
            @change="handleEditorChange" />
          <div
            v-if="!selectFileData.grammarCheck"
            class="footer-action">
            <BkButton
              size="small"
              theme="primary"
              @click="handleGrammarCheck">
              <DbIcon type="right-shape" />
              <span class="ml-4">{{ t('语法检测') }}</span>
            </BkButton>
          </div>
          <template v-else>
            <SyntaxChecking
              v-if="selectFileData.isUploading"
              class="syntax-checking" />
            <SyntaxError
              v-else-if="selectFileData.isUploadFailed"
              class="syntax-error" />
            <SyntaxSuccess
              v-else-if="selectFileData.messageList.length < 1"
              class="syntax-success" />
          </template>
        </template>
      </BkLoading>
      <div
        v-else
        style="
          display: flex;
          height: 100%;
          align-items: center;
          justify-content: center;
          font-size: 12px;
          color: #c4c6cc;
        ">
        <DbIcon
          class="mr-4"
          type="attention" />
        {{ t('请添加 SQL 文件') }}
      </div>
    </template>
  </BkResizeLayout>
</template>
<script setup lang="ts">
  import { onActivated, watch } from 'vue';
  import { useI18n } from 'vue-i18n';

  import { useMarkChanged } from '@hooks';

  import { useSqlImport } from '@stores';

  import Editor from '../editor/Index.vue';
  import useEditableFileContent from '../hooks/useEditableFileContent';
  import RenderFileList, { createFileData } from '../RenderFileList.vue';

  import SyntaxChecking from './components/SyntaxChecking.vue';
  import SyntaxError from './components/SyntaxError.vue';
  import SyntaxSuccess from './components/SyntaxSuccess.vue';

  interface Props {
    clusterVersionList: string[];
  }

  type Emits = (e: 'grammar-check', doCheck: boolean, checkPass: boolean) => void;

  interface Expose {
    getValue: () => Promise<{
      script_files: string[];
    }>;
  }

  const props = defineProps<Props>();
  const emits = defineEmits<Emits>();

  const modelValue = defineModel<string[]>({
    required: true,
  });

  const genFilename = (() => {
    let index = 0;
    return () => {
      index = index + 1;
      return `sql_${index}.sql`;
    };
  })();

  const { dbType: currentDbType, grammarCheckHandle } = useSqlImport();
  const { t } = useI18n();

  // 标记所在内容（弹层内或页面上）已编辑
  const markChanged = useMarkChanged();

  const {
    fetchFileContentByFileName,
    fileDataMap: uploadFileDataMap,
    fileNameList: uploadFileNameList,
    initEditableFile,
    isContentLoading,
    selectFileData,
    selectFileName,
  } = useEditableFileContent(modelValue);

  let isInnerChange = false;
  // 内容回填时需要根据文件名获取文件内容
  watch(
    modelValue,
    () => {
      if (isInnerChange) {
        isInnerChange = false;
        return;
      }
      if (modelValue.value.length < 1) {
        // 外部清空（如切换 SQL 来源）时同步清空内部文件列表：
        // 组件被 KeepAlive 缓存，否则切回来 onActivated 会把旧 SQL 重新写回 modelValue
        uploadFileNameList.value = [];
        uploadFileDataMap.value = {};
        selectFileName.value = '';
        return;
      }
      initEditableFile();
      // 默认选中第一个文件
      [selectFileName.value] = uploadFileNameList.value;
      fetchFileContentByFileName(uploadFileDataMap.value[selectFileName.value].realFilePath);
      emits('grammar-check', true, true);
    },
    {
      immediate: true,
    },
  );

  const triggerChange = (shouldMarkChanged = true) => {
    if (shouldMarkChanged) {
      markChanged();
    }
    isInnerChange = true;
    modelValue.value = uploadFileNameList.value.map((fileName) => uploadFileDataMap.value[fileName].realFilePath);
  };

  const triggerGramarCheckChange = () => {
    let doCheck = true;
    let checkPass = true;
    Object.values(uploadFileDataMap.value).forEach((item) => {
      // 内容被清空的文件也视为未检测：realFilePath 仍是本地生成名、从未上传，放行会提交指向不存在文件的单据
      if (!item.grammarCheck) {
        doCheck = false;
        return;
      }
      if (item.isCheckFailded) {
        checkPass = false;
      }
    });
    emits('grammar-check', doCheck, checkPass);
  };

  const handleCreateFile = () => {
    const fileName = genFilename();

    uploadFileNameList.value = [...uploadFileNameList.value, fileName];
    uploadFileDataMap.value[fileName] = createFileData({
      content: '-- Please enter the SQL statement\n\n',
      grammarCheck: undefined,
      isCheckFailded: false,
      isSuccess: false,
      isUploadFailed: false,
      isUploading: false,
      messageList: [],
      realFilePath: fileName,
    });
    selectFileName.value = fileName;
    emits('grammar-check', false, false);
    triggerChange();
  };

  // 文件排序
  const handleFileSortChange = () => {
    triggerChange();
  };

  const handleRemoveFile = (filename: string) => {
    const lastUploadFileDataMap = { ...uploadFileDataMap.value };

    delete lastUploadFileDataMap[filename];
    uploadFileDataMap.value = lastUploadFileDataMap;

    // 如果删除的是当前选中的文件，则重新选择第一个文件
    if (filename === selectFileName.value && uploadFileNameList.value.length > 0) {
      [selectFileName.value] = uploadFileNameList.value;
    } else {
      selectFileName.value = '';
    }

    triggerGramarCheckChange();
    triggerChange();
  };

  const handleGrammarCheck = () => {
    const currentFileData = uploadFileDataMap.value[selectFileName.value];

    currentFileData.isUploading = true;
    const params = new FormData();

    params.append('sql_content', currentFileData.content);
    props.clusterVersionList.forEach((version, index) => {
      params.append(`versions[${index}]`, version);
    });
    params.append('cluster_type', currentDbType);

    grammarCheckHandle(params)
      .then((data) => {
        const [realFilePath] = Object.keys(data);
        const [fileCheckResult] = Object.values(data);
        if (!fileCheckResult) {
          return Promise.reject();
        }
        currentFileData.messageList = fileCheckResult.messageList;
        currentFileData.isCheckFailded = fileCheckResult.isError;
        currentFileData.grammarCheck = fileCheckResult;
        currentFileData.isSuccess = true;
        currentFileData.realFilePath = realFilePath;
      })
      .catch(() => {
        currentFileData.isUploadFailed = true;
        emits('grammar-check', true, false);
      })
      .finally(() => {
        currentFileData.isUploading = false;
        triggerGramarCheckChange();
      });
  };

  const handleEditorChange = () => {
    selectFileData.value.grammarCheck = undefined;
    markChanged();
    triggerGramarCheckChange();
  };

  onActivated(() => {
    triggerChange(false);
  });

  defineExpose<Expose>({
    getValue() {
      return Promise.resolve({
        script_files: uploadFileNameList.value.map((fileName) => uploadFileDataMap.value[fileName].realFilePath),
      });
    },
  });
</script>
<style lang="less">
  .oracle-sql-execute-file-manual-input {
    position: relative;
    height: 500px;
    background: #1a1a1a;

    .bk-resize-layout-aside {
      border: none;
    }

    .create-file-btn {
      display: flex;
      height: 36px;
      padding: 0 8px;
      font-size: 12px;
      color: #c4c6cc;
      cursor: pointer;
      background: rgb(255 255 255 / 8%);
      border-radius: 2px;
      align-items: center;
      justify-content: center;

      &:hover {
        background: rgb(255 255 255 / 20%);
      }
    }

    .footer-action {
      position: absolute;
      right: 0;
      bottom: 0;
      left: 0;
      z-index: 1;
      display: flex;
      height: 48px;
      padding-left: 16px;
      background: #212121;
      border-radius: 0 0 2px 2px;
      align-items: center;
    }

    .syntax-checking,
    .syntax-success,
    .syntax-error {
      position: absolute;
      right: 0;
      bottom: 0;
      left: 0;
    }
  }
</style>
