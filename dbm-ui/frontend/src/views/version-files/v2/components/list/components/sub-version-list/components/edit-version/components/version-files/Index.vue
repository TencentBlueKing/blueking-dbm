<template>
  <div
    class="version-files-table-container"
    :class="{ 'is-valid-error': isValidError }">
    <table class="version-files-table">
      <thead>
        <tr>
          <th style="width: 37%">{{ t('文件') }}</th>
          <th style="width: 17%">OS</th>
          <th style="width: 37%">{{ t('OS版本') }}</th>
          <th style="width: 9%"></th>
        </tr>
      </thead>
      <tbody>
        <VersionRow
          v-for="(item, index) in tableData"
          :key="item.rowKey"
          ref="versionRowRefs"
          :data="item"
          :err-msg="item.errMsg"
          :is-applied="isApplied"
          :is-only-one-file="isOnlyOneFile"
          :percentage="item.percentage"
          :selected-systems="selectedSystems"
          :selected-versions="selectedVersions"
          :status="item.status"
          @delete="() => handleDeleteRow(index)"
          @replace="() => handleReplaceRow(index)"
          @retry="() => handleRetryRow(index)"
          @system-os-type-change="handleOsTypeChange"
          @system-os-version-change="handleOsVersionChange" />
      </tbody>
    </table>
    <UploadFile
      v-show="tableData.length === 0"
      ref="uploadFileRef"
      :db-type="dbType"
      :distribution="distribution"
      :pkg-type="pkgType"
      :uploaded-file-names="uploadedFileNames"
      :version="version" />
    <input
      ref="replaceInputRef"
      :accept="replaceAccept"
      style="display: none"
      type="file"
      @change="handleReplaceInputChange" />
  </div>
</template>
<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import type { DBTypes } from '@common/const';

  import { messageWarn, random } from '@utils';

  import UploadFile from './components/UploadFile.vue';
  import VersionRow from './components/VersionRow.vue';

  type RowStatus = 'uploading' | 'staged' | 'failed';

  interface TableRow {
    errMsg?: string;
    id?: number;
    md5: string;
    name: string;
    path: string;
    percentage: number;
    permit_os?: string[];
    permit_os_type?: string;
    rowKey: string;
    size: number;
    status?: RowStatus;
    tempId?: string;
    uid: number;
  }

  interface Props {
    data?: (Omit<TableRow, 'rowKey' | 'percentage' | 'uid' | 'status'>)[];
    dbType: DBTypes;
    distribution?: string;
    isApplied?: boolean;
    pkgType: string;
    version: string;
  }

  interface Emits {
    (e: 'uploadingChange', isUploading: boolean): void;
    (e: 'valueChange'): void;
  }

  interface Exposes {
    getValue: () => ReturnType<InstanceType<typeof VersionRow>['getValue']>[] | string;
    isUploading: () => boolean;
  }

  const props = withDefaults(defineProps<Props>(), {
    data: undefined,
    isApplied: false,
  });

  const emits = defineEmits<Emits>();

  const { t } = useI18n();

  const uploadFileRef = ref<InstanceType<typeof UploadFile>>();
  const versionRowRefs = ref<InstanceType<typeof VersionRow>[]>([]);
  const selectedSystems = ref<Set<string>>(new Set());
  const selectedVersions = ref<Record<string, Set<string>>>({});
  const isValidError = ref(false);
  const tableData = ref<TableRow[]>([]);
  const uploadSyncedUids = new Set<number>();
  const replaceInputRef = ref<HTMLInputElement>();
  let replacingRowKey = '';

  const replaceAccept = computed(() => (['mysql', 'mysql-proxy'].includes(props.pkgType) ? '.tar.gz,.tar.xz' : ''));

  const uploadedFileNames = computed(() =>
    tableData.value.filter((item) => item.status === 'staged' || !item.status).map((item) => item.name),
  );
  const isOnlyOneFile = computed(
    () => tableData.value.filter((item) => item.status === 'staged' || !item.status).length === 1,
  );
  const isUploading = computed(() => tableData.value.some((item) => item.status === 'uploading'));

  watch(isUploading, (value) => emits('uploadingChange', value), { immediate: true });

  // Watch existing data from parent (edit mode)
  watch(
    () => props.data,
    () => {
      const existingRows = props.data
        ? props.data.map((item) => ({
            ...item,
            percentage: 100,
            rowKey: random(),
            status: undefined as RowStatus | undefined,
            uid: 0,
          }))
        : [];
      tableData.value = existingRows;
    },
    { immediate: true },
  );

  // Watch DbUpload's internal fileList for upload progress
  watch(
    () => {
      const list = uploadFileRef.value?.uploadRef?.fileList;
      if (!list || list.length === 0) return [];
      return list.map((f) => ({
        errMsg: f.errMsg,
        name: f.name,
        percentage: f.percentage,
        response: f.response,
        size: f.size,
        status: f.status,
        uid: f.uid,
      }));
    },
    (snapshots) => {
      if (!snapshots) return;

      let changed = false;

      snapshots.forEach((snap) => {
        // Skip uids we've already synced as success
        if (uploadSyncedUids.has(snap.uid)) return;

        const existingRowIndex = tableData.value.findIndex((row) => row.uid === snap.uid);

        if (snap.status === 'uploading') {
          changed = true;
          if (existingRowIndex >= 0) {
            // Update progress for existing upload row
            tableData.value[existingRowIndex].percentage = snap.percentage || 0;
          } else {
            // New upload
            tableData.value.push({
              errMsg: undefined,
              md5: '',
              name: snap.name || '',
              path: '',
              percentage: snap.percentage || 0,
              rowKey: random(),
              size: snap.size || 0,
              status: 'uploading',
              tempId: '',
              uid: snap.uid,
            });
          }
        } else if (snap.status === 'success') {
          changed = true;
          if (existingRowIndex >= 0) {
            const row = tableData.value[existingRowIndex];
            const responseData = (snap.response as { data?: { fullPath?: string; md5?: string; name?: string; size?: number } })?.data;
            row.md5 = responseData?.md5 ?? '';
            row.name = responseData?.name ?? snap.name;
            row.path = responseData?.fullPath ?? '';
            row.size = responseData?.size ?? snap.size;
            row.tempId = responseData?.fullPath ?? '';
            row.status = 'staged';
            row.percentage = 100;
            row.errMsg = undefined;
          }
          uploadSyncedUids.add(snap.uid);
          // Clean up from upload list
          nextTick(() => {
            const fileEntry = uploadFileRef.value?.uploadRef?.fileList?.find((f) => f.uid === snap.uid);
            if (fileEntry) uploadFileRef.value?.uploadRef?.handleRemove(fileEntry);
          });
        } else if (snap.status === 'fail') {
          changed = true;
          if (existingRowIndex >= 0) {
            const row = tableData.value[existingRowIndex];
            row.status = 'failed';
            row.errMsg = snap.errMsg || t('上传失败，请重试');
            row.percentage = 0;
          }
          // Keep FAIL entries in fileList for retry, but mark as synced
          uploadSyncedUids.add(snap.uid);
        }
      });

      if (changed) {
        emits('valueChange');
      }
    },
    { deep: true, immediate: true },
  );

  const handleOsTypeChange = (isInit: boolean) => {
    if (!isInit) {
      emits('valueChange');
    }
    selectedSystems.value.clear();
    selectedVersions.value = {};
    versionRowRefs.value.forEach((item) => {
      const system = item.getSelectedSystem();
      if (!system) {
        return;
      }

      if (!selectedVersions.value[system]) {
        selectedVersions.value[system] = new Set();
      }
      selectedSystems.value.add(system);
      const versions = item.getSelectedVersions();
      versions.forEach((version) => {
        selectedVersions.value[system].add(version);
      });
    });
  };

  const handleOsVersionChange = () => {
    emits('valueChange');
  };

  const handleDeleteRow = (index: number) => {
    const row = tableData.value[index];
    // If this was an uploading row, clean up from DbUpload's fileList
    if (row.uid && row.status !== 'staged' && row.status !== undefined) {
      const fileEntry = uploadFileRef.value?.uploadRef?.fileList?.find((f) => f.uid === row.uid);
      if (fileEntry) {
        uploadFileRef.value?.uploadRef?.handleRemove(fileEntry);
      }
      uploadSyncedUids.delete(row.uid);
    }
    tableData.value.splice(index, 1);
    if (tableData.value.length === 0) {
      selectedSystems.value.clear();
      selectedVersions.value = {};
    }
    emits('valueChange');
  };

  const handleReplaceRow = (index: number) => {
    // 仅记录待替换行并打开文件选择框，用户确认选择文件后再执行替换
    const row = tableData.value[index];
    if (!row) return;
    replacingRowKey = row.rowKey;
    if (replaceInputRef.value) {
      replaceInputRef.value.value = '';
      replaceInputRef.value.click();
    }
  };

  const handleReplaceInputChange = async (event: Event) => {
    const target = event.target as HTMLInputElement;
    const file = target.files?.[0];
    const rowKey = replacingRowKey;
    replacingRowKey = '';
    target.value = '';

    // 用户取消选择或未选择文件：不做任何替换
    if (!file || !rowKey) return;

    const index = tableData.value.findIndex((item) => item.rowKey === rowKey);
    if (index < 0) return;

    // 与其它行重名校验（排除当前被替换行）
    const isDuplicate = tableData.value.some((item, idx) => idx !== index && item.name === file.name);
    if (isDuplicate) {
      messageWarn(t('已存在同名文件「x」', { x: file.name }));
      return;
    }

    const uploadRef = uploadFileRef.value?.uploadRef;
    if (!uploadRef) return;

    const oldRow = tableData.value[index];
    // 移除旧行后等待 excludeNames 同步到上传组件，避免同名替换被拦截
    tableData.value.splice(index, 1);
    await nextTick();
    const existedUids = new Set((uploadRef.fileList || []).map((f) => f.uid));
    uploadRef.handleFiles([file]);
    const newEntry = (uploadRef.fileList || []).find((f) => !existedUids.has(f.uid));

    if (!newEntry) {
      // 上传未被接受，恢复旧行
      tableData.value.splice(index, 0, oldRow);
      return;
    }

    // 在原位置插入新的上传行，后续进度由 fileList watcher 同步
    tableData.value.splice(index, 0, {
      errMsg: undefined,
      md5: '',
      name: newEntry.name || file.name,
      path: '',
      percentage: newEntry.percentage || 0,
      rowKey: random(),
      size: newEntry.size || file.size,
      status: 'uploading',
      tempId: '',
      uid: newEntry.uid,
    });

    nextTick(() => {
      handleOsTypeChange(true);
    });
    emits('valueChange');
  };

  const handleRetryRow = (index: number) => {
    const row = tableData.value[index];
    if (!row.uid) return;

    // Find the original upload entry in fileList
    const fileEntry = uploadFileRef.value?.uploadRef?.fileList?.find((f) => f.uid === row.uid);
    if (fileEntry) {
      // Reset row state
      tableData.value[index] = {
        ...row,
        errMsg: undefined,
        percentage: 0,
        rowKey: random(),
        status: 'uploading',
      };
      // Allow the watch to process this uid again
      uploadSyncedUids.delete(row.uid);
      // Trigger retry in DbUpload
      nextTick(() => {
        uploadFileRef.value?.uploadRef?.handleRetry(fileEntry);
      });
    }
    emits('valueChange');
  };

  defineExpose<Exposes>({
    getValue() {
      isValidError.value = false;

      // Only count staged rows (or rows with no status, i.e., pre-existing data)
      const stagedRows = tableData.value.filter((item) => !item.status || item.status === 'staged');

      if (tableData.value.length === 0) {
        isValidError.value = true;
        return t('请至少添加 1 个版本文件');
      }

      if (tableData.value.some((item) => item.status === 'uploading')) {
        isValidError.value = true;
        return t('请等待文件上传完成');
      }

      if (tableData.value.some((item) => item.status === 'failed')) {
        isValidError.value = true;
        return t('存在失败文件，请重试或删除');
      }

      if (stagedRows.length === 0) {
        isValidError.value = true;
        return t('请至少添加 1 个版本文件');
      }

      const filesInfo = versionRowRefs.value.map((item) => item.getValue());
      if (filesInfo.some((item) => !item.permit_os.length || !item.permit_os_type)) {
        isValidError.value = true;
        return t('请补全版本文件信息');
      }

      return filesInfo;
    },
    isUploading: () => isUploading.value,
  });
</script>
<style lang="less">
  .version-files-table-container {
    width: 100%;
    border: 1px solid transparent;
    box-sizing: border-box;

    &.is-valid-error {
      border-color: #ed3f14;
    }

    .version-files-table {
      width: 100%;
      font-family: MicrosoftYaHei, sans-serif;
      font-size: 12px;
      table-layout: fixed;

      thead {
        border-bottom: 4px solid #fff;
      }

      th {
        padding-left: 16px;
        margin-bottom: 4px;
        font-weight: normal;
        color: #313238;
        background: #f0f1f5;
      }

      tbody {
        tr {
          border-bottom: 10px solid #fff;
        }
      }

      td {
        padding: 5px 16px;
        background: #f5f7fa;
      }
    }
  }
</style>
