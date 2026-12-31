<!--
 * TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
 *
 * Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License athttps://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
-->
<template>
  <DbSideslider
    ref="sideslider"
    :before-close="handleBeforeClose"
    class="schema-sql-sideslider"
    :is-show="isShow"
    :width="1080"
    @update:is-show="handleClose">
    <template #header>
      <div class="schema-sql-header">
        <span class="schema-sql-title">{{ t('目标表结构') }}</span>
        <span
          class="schema-sql-context"
          :title="`${sourceDomain} → ${targetDomain}`">
          {{ sourceDomain }} → {{ targetDomain }}
        </span>
      </div>
    </template>
    <div class="schema-sql-workbench">
      <BkAlert
        v-if="error"
        class="schema-sql-error"
        theme="danger"
        :title="error" />
      <BkLoading
        class="schema-sql-loading"
        color="#2f3036"
        :loading="loading || saving || tablesLoading">
        <div class="schema-sql-body">
          <div class="schema-sql-list">
            <div class="schema-sql-list-header">{{ t('表清单') }}</div>
            <div class="schema-sql-search">
              <DbInput
                v-model="search"
                clearable
                :placeholder="t('搜索表名')"
                size="small"
                type="search" />
            </div>
            <div class="schema-sql-items">
              <div
                v-for="(tables, db) in groupedTables"
                :key="db"
                class="schema-sql-group">
                <div class="schema-sql-db">{{ db || '--' }}</div>
                <button
                  v-for="table in tables"
                  :key="`${db}.${table.table_name}.${table.line}`"
                  class="schema-sql-table"
                  :class="{ 'is-active': activeLine === table.line, 'is-warn': !table.shard_key }"
                  type="button"
                  @click="handleLocate(table)">
                  <span
                    class="schema-sql-status"
                    :class="{ 'is-warn': !table.shard_key }">
                    <DbIcon
                      v-if="!table.shard_key"
                      type="attention" />
                    <span
                      v-else
                      class="schema-sql-status-dot" />
                  </span>
                  <span
                    class="schema-sql-table-name"
                    :title="table.table_name">
                    {{ table.table_name }}
                  </span>
                  <span
                    class="schema-sql-table-meta"
                    :class="{ 'schema-sql-danger': !table.shard_key }">
                    <span>shardkey:</span>
                    <span
                      class="schema-sql-table-key"
                      :title="table.shard_key || ''">
                      {{ table.shard_key || '--' }}
                    </span>
                  </span>
                </button>
              </div>
            </div>
            <div class="schema-sql-summary">
              {{ readonly && !filePath ? '--' : t('共 n 张表', { n: schemaTableCount }) }}
              <span
                v-if="missingTables.length"
                class="schema-sql-danger">
                {{ t('n 张缺 shardkey', { n: missingTables.length }) }}
              </span>
            </div>
          </div>
          <div class="schema-sql-editor-pane">
            <div class="schema-sql-toolbar">
              <span>{{ t('SQL 文件编辑') }}</span>
              <div class="schema-sql-actions">
                <BkButton
                  :disabled="loading || saving || !filePath"
                  text
                  theme="primary"
                  @click="handleDownload">
                  {{ t('下载') }}
                </BkButton>
                <BkButton
                  v-if="!readonly"
                  :disabled="loading"
                  text
                  theme="primary"
                  @click="fileRef?.click()">
                  {{ t('替换') }}
                </BkButton>
              </div>
              <input
                ref="file"
                accept=".sql"
                hidden
                type="file"
                @change="handleUpload" />
            </div>
            <div
              ref="editorContainer"
              class="schema-sql-editor" />
            <MessageList
              v-if="grammarMessages"
              class="schema-sql-check-result"
              :data="grammarMessages"
              @goto-line="handleGotoLine" />
            <SyntaxError
              v-if="grammarFailed"
              class="schema-sql-check-result" />
            <div
              v-if="!readonly"
              class="schema-sql-footer-action">
              <BkButton
                v-bk-tooltips="{ content: t('请输入 SQL 语句'), disabled: !!draft.trim() }"
                :disabled="loading || saving || tablesLoading || !draft.trim()"
                :loading="grammarChecking"
                size="small"
                theme="primary"
                @click="handleGrammarCheck">
                <DbIcon type="right-shape" />
                <span class="ml-4">{{ t('语法检测') }}</span>
              </BkButton>
            </div>
          </div>
        </div>
      </BkLoading>
    </div>
    <template #footer>
      <span
        v-if="!readonly"
        v-bk-tooltips="{ content: confirmButtonTips || '', disabled: canConfirm }"
        class="schema-sql-confirm-action mr-8">
        <BkButton
          class="w-88"
          :disabled="!canConfirm"
          :loading="saving"
          theme="primary"
          @click="handleConfirm">
          {{ t('确定') }}
        </BkButton>
      </span>
      <BkButton
        class="w-88"
        @click="handleCancelClick">
        {{ readonly ? t('关闭') : t('取消') }}
      </BkButton>
    </template>
  </DbSideslider>
</template>
<script setup lang="ts">
  import InfoBox from 'bkui-vue/lib/info-box';
  import dayjs from 'dayjs';
  import * as monaco from 'monaco-editor';
  import { useI18n } from 'vue-i18n';

  import { grammarCheck } from '@services/source/mysqlSqlImport';
  import { getDtsSchemaShardkey, getDtsSchemaSql } from '@services/source/mysqlToolbox';
  import { createBkrepoAccessToken, getFileContent } from '@services/source/storage';
  import { getTaskflowDetails } from '@services/source/taskflow';

  import { DBTypes } from '@common/const';

  import { createBkrepoHeaders, createBkrepoUploadUrl, createXhrUpload } from '@components/db-upload/utils/bkrepo';

  import MessageList, {
    type IMessageList,
  } from '@views/db-manage/common/sql-execute/mysql-execute-objects/components/components/render-sql/components/editor/MessageList.vue';
  import SyntaxError from '@views/db-manage/common/sql-execute/mysql-execute-objects/components/components/render-sql/components/manual-input/components/SyntaxError.vue';

  import { downloadUrl, generateBkRepoDownloadUrl, markPageChanged, random } from '@utils';

  import { useTimeoutPoll } from '@vueuse/core';

  import type { SchemaStats } from '../../schemaSql';

  type SchemaTable = {
    db: string;
  } & Awaited<ReturnType<typeof getDtsSchemaShardkey>>['db_tables'][number]['tables'][number];

  interface Props {
    focusMissing?: boolean;
    readonly?: boolean;
    // created_by 由组件在每次调用时注入（调用当时的时间），不由业务页面传入。
    requestParams?: Omit<ServiceParameters<typeof getDtsSchemaSql>, 'created_by'>;
    schemaFilePath?: string;
    sourceDomain?: string;
    sql?: string;
    targetDomain?: string;
  }

  type Emits = {
    (e: 'confirm', sql: string, filePath: string, stats: SchemaStats): void;
    (e: 'status', status: 'loading' | 'error' | 'idle'): void;
  };

  const props = withDefaults(defineProps<Props>(), {
    focusMissing: false,
    readonly: false,
    requestParams: undefined,
    schemaFilePath: '',
    sourceDomain: '',
    sql: '',
    targetDomain: '',
  });
  const emits = defineEmits<Emits>();
  const isShow = defineModel<boolean>('isShow', { default: false });
  const { t } = useI18n();
  const sidesliderRef = useTemplateRef('sideslider');
  const editorContainerRef = useTemplateRef('editorContainer');
  const fileRef = useTemplateRef('file');
  const draft = ref('');
  const search = ref('');
  const activeLine = ref<number>();
  const error = ref('');
  const loading = ref(false);
  const saving = ref(false);
  const loadFailed = ref(false);
  const filePath = ref('');
  const schemaTables = ref<SchemaTable[]>([]);
  const schemaTableCount = ref(0);
  const tablesLoading = ref(false);
  let tablesVersion = 0;
  let parsedSql: string | undefined;
  let uploadedDraft: { path: string; sql: string } | undefined;
  const grammarChecking = ref(false);
  const grammarFailed = ref(false);
  const grammarPassed = ref<boolean>();
  const grammarMessages = ref<IMessageList>();
  let grammarVersion = 0;
  let rootId = '';
  let original = '';
  let requestVersion = 0;
  let editor: monaco.editor.IStandaloneCodeEditor | undefined;
  let editorSubscription: monaco.IDisposable | undefined;

  const missingTables = computed(() => schemaTables.value.filter((table) => !table.shard_key));
  const confirmButtonTips = computed(() => {
    if (loading.value || saving.value || tablesLoading.value || grammarChecking.value) return t('加载中');
    if (loadFailed.value) return t('加载失败');
    if (!draft.value.trim()) return t('请输入 SQL 语句');
    if (grammarFailed.value || grammarPassed.value === false) return t('语法检测失败');
    if (grammarPassed.value === undefined) return t('先执行语法检测');
    if (!schemaTableCount.value) return t('文件中未识别到 CREATE TABLE 语句，请检查后再上传');
    return false;
  });
  const canConfirm = computed(() => !confirmButtonTips.value);
  const groupedTables = computed(() => {
    const result: Record<string, SchemaTable[]> = Object.create(null);
    const keyword = search.value.toLowerCase();
    schemaTables.value.forEach((table) => {
      if (!`${table.db}.${table.table_name}`.toLowerCase().includes(keyword)) return;
      (result[table.db] ||= []).push(table);
    });
    return result;
  });

  const handleGotoLine = (line: number) => {
    const model = editor?.getModel();
    if (!model || !Number.isInteger(line) || line < 1 || line > model.getLineCount()) return;
    editor?.revealLineInCenter(line);
    editor?.setPosition({ column: 1, lineNumber: line });
    editor?.focus();
  };

  const handleLocate = (table: SchemaTable) => {
    activeLine.value = table.line;
    handleGotoLine(table.line);
  };

  const resetGrammarCheck = () => {
    grammarVersion += 1;
    grammarChecking.value = false;
    grammarFailed.value = false;
    grammarPassed.value = undefined;
    grammarMessages.value = undefined;
  };

  const uploadSchemaSql = async (sql: string, path: string) => {
    const version = requestVersion;
    const file = new File([sql], path.slice(path.lastIndexOf('/') + 1), { type: 'application/sql' });
    const url = await createBkrepoUploadUrl(`/${path}`);
    if (version !== requestVersion || !isShow.value) return;
    await new Promise<void>((resolve, reject) => {
      createXhrUpload({
        headers: createBkrepoHeaders(),
        onError: reject,
        onProgress: () => {},
        onSuccess: () => resolve(),
        rawFile: file,
        url,
      });
    });
  };

  const fetchSchemaTables = async () => {
    if (parsedSql === draft.value || (props.readonly && !filePath.value)) return;
    const version = ++tablesVersion;
    const sql = draft.value;
    const request = requestVersion;
    tablesLoading.value = true;
    try {
      let path = filePath.value.replace(/^\/+/, '');
      // 编辑后的内容用临时副本解析，不提前覆盖原文件，取消仍可丢弃修改。
      if (sql !== original || !path) {
        if (uploadedDraft?.sql === sql) {
          path = uploadedDraft.path;
        } else {
          path = `mysql/dts_schema/${window.PROJECT_CONFIG.BIZ_ID}/${random()}_schema.sql`;
          await uploadSchemaSql(sql, path);
          if (version !== tablesVersion || request !== requestVersion || !isShow.value) return;
          uploadedDraft = { path, sql };
        }
      }
      if (version !== tablesVersion || request !== requestVersion || !isShow.value) return;
      const separator = path.lastIndexOf('/');
      const data = await getDtsSchemaShardkey({ file: path.slice(separator + 1), path: path.slice(0, separator) });
      if (version !== tablesVersion || request !== requestVersion || !isShow.value) return;
      schemaTables.value = data.db_tables.flatMap((db) => db.tables.map((table) => ({ ...table, db: db.db_name })));
      schemaTableCount.value = data.total_table_count;
      parsedSql = sql;
      if (props.focusMissing && missingTables.value[0]) handleLocate(missingTables.value[0]);
    } finally {
      if (version === tablesVersion) tablesLoading.value = false;
    }
  };

  const handleGrammarCheck = async () => {
    if (
      props.readonly ||
      loading.value ||
      saving.value ||
      tablesLoading.value ||
      grammarChecking.value ||
      !draft.value.trim()
    )
      return;
    resetGrammarCheck();
    const version = grammarVersion;
    const sql = draft.value;
    grammarChecking.value = true;
    try {
      await fetchSchemaTables();
      if (version !== grammarVersion || !isShow.value) return;
      loadFailed.value = false;
      error.value = '';
      const params = new FormData();
      params.append('sql_content', sql);
      params.append('cluster_type', DBTypes.TENDBCLUSTER);
      params.append(
        'execute_objects',
        JSON.stringify([
          {
            dbnames: ['test'],
            ignore_dbnames: [],
            line_id: 1,
            sql_files: ['/'],
          },
        ]),
      );
      const data = await grammarCheck(params);
      if (version !== grammarVersion || !isShow.value) return;
      const [result] = Object.values(data);
      if (!result) throw new Error('empty grammar check result');
      grammarPassed.value = !result.isError;
      grammarMessages.value = result.messageList;
    } catch {
      if (version === grammarVersion && isShow.value) grammarFailed.value = true;
    } finally {
      if (version === grammarVersion) grammarChecking.value = false;
    }
  };

  const resetSchemaTables = () => {
    tablesVersion += 1;
    tablesLoading.value = false;
    schemaTables.value = [];
    schemaTableCount.value = 0;
    activeLine.value = undefined;
    parsedSql = undefined;
    uploadedDraft = undefined;
  };
  watch(
    draft,
    () => {
      resetGrammarCheck();
      resetSchemaTables();
    },
    { flush: 'sync' },
  );
  watch(saving, (value) => editor?.updateOptions({ readOnly: props.readonly || value }), { flush: 'sync' });

  const disposeEditor = () => {
    editorSubscription?.dispose();
    editorSubscription = undefined;
    const model = editor?.getModel();
    editor?.dispose();
    model?.dispose();
    editor = undefined;
  };

  const handleClose = () => {
    isShow.value = false;
  };

  const confirmDiscard = (title: string) =>
    new Promise<boolean>((resolve) => {
      InfoBox({
        cancelText: t('取消'),
        confirmText: t('确定'),
        onCancel: () => resolve(false),
        onConfirm: () => resolve(true),
        title,
      });
    });

  const handleBeforeClose = async () => {
    if (saving.value) return false;
    if (!props.readonly && draft.value !== original && !(await confirmDiscard(t('放弃本次修改？')))) return false;
    return true;
  };

  const handleCancelClick = async () => {
    if (await sidesliderRef.value!.beforeClose()) handleClose();
  };

  const handleConfirm = async () => {
    if (props.readonly || !canConfirm.value) return;
    const version = requestVersion;
    const sql = draft.value;
    // 旧单据只有 SQL 原文时补建文件；已有路径始终覆盖原文件，不更换任务文件名。
    const path =
      filePath.value.replace(/^\/+/, '') || `mysql/dts_schema/${window.PROJECT_CONFIG.BIZ_ID}/${random()}_schema.sql`;
    const needsSave = sql !== original || !filePath.value;
    saving.value = true;
    error.value = '';
    try {
      if (needsSave) {
        await uploadSchemaSql(sql, path);
      }
      if (version !== requestVersion || !isShow.value) return;
      filePath.value = path;
      original = sql;
      emits('confirm', sql, path, { missing: missingTables.value.length, total: schemaTableCount.value });
      // 内容未变更（仅有语法检测）时不算编辑，不触发页面离开确认
      if (needsSave) {
        markPageChanged();
      }
      saving.value = false;
      handleClose();
    } catch {
      if (version === requestVersion && isShow.value) error.value = t('SQL 文件上传失败，请重试');
    } finally {
      if (version === requestVersion) saving.value = false;
    }
  };

  const handleFail = (version: number) => {
    if (version !== requestVersion || !isShow.value) return;
    loadFailed.value = true;
    error.value = t('加载失败');
    emits('status', 'error');
    loading.value = false;
  };

  // content 为 sql 语句，path 为制品库相对路径（与入参 file_path 同值），url 为绝对路径。
  const fetchSchemaFile = async (version: number) => {
    try {
      const result = await getFileContent({ file_path: filePath.value });
      if (version !== requestVersion || !isShow.value) return;
      if (!result.content.trim()) throw new Error('empty schema');
      filePath.value = result.path;
      draft.value = result.content;
      original = result.content;
      editor?.setValue(result.content);
      await fetchSchemaTables();
      if (version !== requestVersion || !isShow.value) return;
      emits('status', 'idle');
      loading.value = false;
    } catch {
      handleFail(version);
    }
  };

  // 下发一次 schema_sql 任务，随后用 root_id 轮询任务状态。
  const startSchemaTask = async (version: number) => {
    if (!props.requestParams) return;
    try {
      const result = await getDtsSchemaSql({
        ...props.requestParams,
        created_by: dayjs().format('YYYY-MM-DD HH:mm:ss'),
      });
      if (version !== requestVersion || !isShow.value) return;
      if (!result.root_id || !result.file_path) throw new Error('invalid schema task');
      rootId = result.root_id;
      filePath.value = result.file_path;
      resume();
    } catch {
      handleFail(version);
    }
  };

  const fetchTaskStatus = async () => {
    const version = requestVersion;
    try {
      const data = await getTaskflowDetails({ rootId });
      if (version !== requestVersion || !isShow.value) return;
      if (data.flow_info.status === 'FINISHED') {
        pause();
        fetchSchemaFile(version);
      } else if (['FAILED', 'REVOKED'].includes(data.flow_info.status)) {
        pause();
        handleFail(version);
      }
    } catch {
      // 单次状态查询失败继续轮询，错误由请求层提示。
    }
  };

  const { pause, resume } = useTimeoutPoll(fetchTaskStatus, 2000, { immediate: false });

  const stopPolling = () => {
    requestVersion += 1;
    pause();
    rootId = '';
  };

  const handleDownload = async () => {
    if (loading.value || saving.value || !filePath.value) return;
    try {
      const tokenResult = await createBkrepoAccessToken({ file_path: filePath.value });
      downloadUrl(generateBkRepoDownloadUrl(tokenResult));
    } catch {
      error.value = t('下载失败');
    }
  };

  const handleUpload = async (event: Event) => {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file || props.readonly || saving.value) return;
    if (!/\.sql$/i.test(file.name)) {
      error.value = t('请上传 .sql 文件');
      return;
    }
    const version = requestVersion;
    const sql = await file.text();
    if (version !== requestVersion || !isShow.value) return;
    if (!sql.trim()) {
      error.value = t('请输入 SQL 语句');
      return;
    }
    if (!(await confirmDiscard(t('替换当前 SQL 文件？'))) || version !== requestVersion) return;
    stopPolling();
    resetGrammarCheck();
    resetSchemaTables();
    error.value = '';
    loadFailed.value = false;
    loading.value = false;
    emits('status', 'idle');
    draft.value = sql;
    editor?.setValue(sql);
  };

  const cleanupSession = () => {
    stopPolling();
    resetGrammarCheck();
    resetSchemaTables();
    disposeEditor();
    filePath.value = '';
    loading.value = false;
    saving.value = false;
  };
  watch(
    isShow,
    (show) => {
      if (show) return;
      cleanupSession();
      // 首次获取未确定时丢弃草稿；失败态保留，单元格提供重新获取。
      if (!loadFailed.value) emits('status', 'idle');
    },
    { flush: 'sync' },
  );

  watch(
    [isShow, editorContainerRef],
    async ([show, container]) => {
      if (!show) return;
      // 侧滑延迟挂载内容，等容器出现后再初始化编辑器和获取 SQL。
      if (!container) return;
      cleanupSession();
      filePath.value = props.schemaFilePath;
      saving.value = false;
      const version = requestVersion;
      search.value = '';
      activeLine.value = undefined;
      error.value = '';
      loadFailed.value = false;
      loading.value = false;
      draft.value = props.sql;
      original = props.sql;
      await nextTick();
      if (!isShow.value || version !== requestVersion || !editorContainerRef.value) return;
      // 背景使用原型的 text-primary 97% + black，与工作台 CSS 保持一致。
      monaco.editor.defineTheme('dts-schema', {
        base: 'vs-dark',
        colors: {
          'editor.background': '#303136',
          'editorLineNumber.foreground': '#ffffff52',
        },
        inherit: true,
        rules: [],
      });
      editor = monaco.editor.create(editorContainerRef.value, {
        automaticLayout: true,
        fontSize: 12,
        language: 'sql',
        lineHeight: 20,
        minimap: { enabled: false },
        padding: { bottom: 24, top: 12 },
        readOnly: props.readonly,
        scrollBeyondLastLine: false,
        theme: 'dts-schema',
        value: draft.value,
      });
      editorSubscription = editor.onDidChangeModelContent(() => {
        draft.value = editor?.getValue() || '';
      });
      if (!props.sql && filePath.value) {
        loading.value = true;
        emits('status', 'loading');
        fetchSchemaFile(version);
      } else if (!props.sql && !props.readonly && props.requestParams) {
        loading.value = true;
        emits('status', 'loading');
        startSchemaTask(version);
      }
      if (props.sql) {
        try {
          await fetchSchemaTables();
        } catch {
          if (version === requestVersion && isShow.value) error.value = t('加载失败');
        }
      }
    },
    { flush: 'post', immediate: true },
  );

  onBeforeUnmount(cleanupSession);
</script>
<style lang="less" scoped>
  .schema-sql-header {
    display: flex;
    min-width: 0;
    align-items: center;
  }

  .schema-sql-title {
    flex-shrink: 0;
  }

  .schema-sql-context {
    padding-left: 16px;
    margin-left: 16px;
    overflow: hidden;
    font-size: 14px;
    font-weight: normal;
    line-height: 20px;
    color: #63656e;
    text-overflow: ellipsis;
    white-space: nowrap;
    border-left: 1px solid #dcdee5;
  }

  .schema-sql-workbench {
    display: flex;
    height: calc(100vh - 100px);
    padding: 12px;
    overflow: hidden;
    background: color-mix(in srgb, #313238 96%, black);
    box-sizing: border-box;
    flex-direction: column;
  }

  .schema-sql-error {
    margin-bottom: 12px;
    flex-shrink: 0;
  }

  .schema-sql-loading {
    flex: 1;
    min-height: 0;
  }

  .schema-sql-body {
    display: flex;
    height: 100%;
    min-height: 0;
    gap: 12px;
  }

  .schema-sql-list {
    display: flex;
    width: 268px;
    min-height: 0;
    overflow: hidden;
    background: color-mix(in srgb, #313238 90%, black);
    border: 1px solid color-mix(in srgb, #fff 14%, transparent);
    border-radius: 3px;
    flex-shrink: 0;
    flex-direction: column;
  }

  .schema-sql-list-header {
    padding: 12px 16px;
    font-size: 14px;
    font-weight: 500;
    line-height: 20px;
    color: #fff;
    border-bottom: 1px solid color-mix(in srgb, #fff 10%, transparent);
  }

  .schema-sql-search {
    padding: 12px 12px 8px;

    :deep(.dbm-input) {
      height: 26px;
      color: #fff;
      background: color-mix(in srgb, #313238 84%, black);
      border-color: color-mix(in srgb, #fff 18%, transparent);

      &.is-focused {
        border-color: #3a84ff;
      }
    }

    :deep(.dbm-input .dbm-input-text) {
      color: #fff;
      background-color: transparent;

      &::placeholder {
        color: color-mix(in srgb, #fff 45%, transparent);
      }
    }

    :deep(.dbm-input .dbm-input-suffix-icon) {
      background-color: transparent;
    }
  }

  .schema-sql-items {
    flex: 1;
    min-height: 0;
    padding-bottom: 8px;
    overflow-y: auto;
  }

  .schema-sql-db {
    position: sticky;
    top: 0;
    padding: 8px 16px;
    font-size: 12px;
    line-height: 16px;
    color: #c4c6cc;
    background: color-mix(in srgb, #313238 84%, black);
  }

  .schema-sql-table {
    display: flex;
    width: 100%;
    padding: 6px 16px;
    font-size: 12px;
    line-height: 16px;
    color: color-mix(in srgb, #fff 82%, transparent);
    text-align: left;
    cursor: pointer;
    background: none;
    border: none;
    gap: 8px;
    align-items: center;

    &:hover {
      background: color-mix(in srgb, #fff 8%, transparent);
    }

    &.is-active {
      color: #fff;
      background: color-mix(in srgb, #3a84ff 45%, black);

      .schema-sql-table-meta {
        color: #fff;
      }

      &.is-warn {
        background: color-mix(in srgb, #ea3636 40%, black);
      }
    }
  }

  .schema-sql-status {
    display: inline-flex;
    width: 12px;
    height: 12px;
    flex-shrink: 0;
    align-items: center;
    justify-content: center;
    color: #2dcb56;

    &.is-warn {
      color: #ff5656;
    }
  }

  .schema-sql-status-dot {
    width: 10px;
    height: 10px;
    background: currentcolor;
    border-radius: 50%;
  }

  .schema-sql-table-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .schema-sql-table-meta {
    display: inline-flex;
    width: 108px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    color: color-mix(in srgb, #fff 55%, transparent);
    flex-shrink: 0;
    align-items: baseline;
  }

  .schema-sql-table-key {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-align: right;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .schema-sql-summary {
    padding: 8px 16px;
    font-size: 12px;
    line-height: 16px;
    color: #c4c6cc;
    border-top: 1px solid color-mix(in srgb, #fff 10%, transparent);
    flex-shrink: 0;
  }

  .schema-sql-danger {
    color: #ff5656;
  }

  .schema-sql-editor-pane {
    display: flex;
    flex: 1;
    min-width: 0;
    overflow: hidden;
    background: color-mix(in srgb, #313238 97%, black);
    border: 1px solid color-mix(in srgb, #fff 14%, transparent);
    border-radius: 3px;
    flex-direction: column;
  }

  .schema-sql-toolbar {
    display: flex;
    padding: 8px 16px;
    font-size: 14px;
    line-height: 20px;
    color: color-mix(in srgb, #fff 62%, transparent);
    background: color-mix(in srgb, #313238 88%, black);
    border-bottom: 1px solid color-mix(in srgb, #fff 10%, transparent);
    flex-shrink: 0;
    align-items: center;
  }

  .schema-sql-actions {
    display: inline-flex;
    margin-left: auto;
    gap: 16px;
    align-items: center;

    :deep(.bk-button.is-text.bk-button-primary:not(.is-disabled)) {
      font-size: 12px;
      color: color-mix(in srgb, #3a84ff 55%, white);

      &:hover {
        color: #fff;
      }
    }
  }

  .schema-sql-editor {
    flex: 1;
    min-height: 0;
  }

  .schema-sql-confirm-action {
    display: inline-block;

    .bk-button.is-disabled {
      pointer-events: none;
    }
  }

  .schema-sql-check-result {
    max-height: 280px;
    overflow-y: auto;
    flex-shrink: 0;
  }

  .schema-sql-footer-action {
    display: flex;
    height: 48px;
    padding-left: 16px;
    background: #212121;
    border-radius: 0 0 2px 2px;
    align-items: center;
    flex-shrink: 0;
  }
</style>
