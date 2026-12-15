import { getFileContent } from '@services/source/storage';

import { useSqlImport } from '@stores';

import SqlFileModel from '@views/db-manage/common/model/sql-file/SqlFile';

import { getSQLFilename } from '@utils';

export default () => {
  const sqlImportStore = useSqlImport();

  const selectFileName = ref('');
  const isContentLoading = ref(false); // 回显
  const fileNameList = shallowRef<Array<string>>([]);
  const fileDataMap = ref<Record<string, SqlFileModel>>({});

  // 当前选择文件数据
  const selectFileData = computed(() => fileDataMap.value[selectFileName.value]);

  const fetchFileContentByFileName = (fileName: string) => {
    const uploadFilePath = sqlImportStore.uploadFilePath;
    if (!uploadFilePath) {
      return;
    }
    isContentLoading.value = true;
    getFileContent({
      file_path: `${uploadFilePath}/${fileName}`,
    })
      .then((data) => {
        const sqlFileName = getSQLFilename(fileName);
        const fileInfo = fileDataMap.value[sqlFileName];
        if (fileInfo) {
          fileDataMap.value[sqlFileName].content = data.content;
          fileDataMap.value[sqlFileName].file = new File([data.content], fileName);
        }
      })
      .finally(() => {
        isContentLoading.value = false;
      });
  };

  watch(
    selectFileName,
    () => {
      // selectFileName 可能先于 fileDataMap 更新（如删除文件后重选首项），取不到对应项时直接跳过，避免读 undefined 抛错
      const fileData = selectFileName.value ? fileDataMap.value[selectFileName.value] : undefined;
      // 重新编辑状态不需要 SQL 文件检测，需要异步获取文件内容
      if (!fileData || fileData.content || fileData.state === SqlFileModel.CHECKING || !fileData.grammarCheck) {
        return;
      }

      fetchFileContentByFileName(fileData.realFilePath);
    },
    {
      immediate: true,
    },
  );

  return {
    fetchFileContentByFileName,
    fileDataMap,
    fileNameList,
    isContentLoading,
    selectFileData,
    selectFileName,
  };
};
