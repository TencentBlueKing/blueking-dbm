<template>
  <div
    ref="rootRef"
    class="tendbcluster-webconsole">
    <div class="top-main">
      <ClusterTabs
        ref="clusterTabsRef"
        :before-close="handleBeforeClose"
        :db-type="dbType"
        @change="handleChangeCurrentCluster"
        @remove-tab="handleClickClearScreen" />
      <UsageHelp
        v-model="showUsageHelp"
        :db-type="dbType" />
      <div class="operate-item-last">
        <FontSetting
          v-model="currentFontConfig"
          @change="handleChangeFontSize" />
        <FullScreen
          v-model="isFullScreen"
          @change="handleClickFullScreen" />
      </div>
    </div>
    <div class="content-main">
      <div
        v-if="!clusterInfo"
        class="placeholder-main">
        <DbIcon
          class="warn-icon"
          type="attention" />
        <span>{{ t('请先添加链接的集群') }}，</span>
        <BkButton
          text
          theme="primary"
          @click="handleShowClustersPanel">
          {{ t('立即添加') }}
        </BkButton>
      </div>
      <template v-else>
        <div class="content-top">
          <div class="content-top-start ml-14">
            <RoleSelect
              v-model="role"
              :list="roleList" />
            <TimeZone v-model="timezone" />
            <CharacterSet v-model="charset" />
          </div>
          <div class="content-top-end">
            <ClearScreen @change="handleClickClearScreen" />
            <ExportData @export="handleClickExport" />
          </div>
        </div>
        <KeepAlive>
          <ConsolePanel
            v-if="clusterInfo"
            :key="clusterInfo.id"
            ref="consolePanelRef"
            :charset="charset"
            :cluster="clusterInfo"
            :role="role"
            :style="currentFontConfig"
            :timezone="timezone" />
        </KeepAlive>
      </template>
    </div>
  </div>
</template>
<script lang="ts" setup>
  import { InfoBox } from 'bkui-vue';
  import screenfull from 'screenfull';
  import type { ComponentProps } from 'vue-component-type-helpers';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import TendbClusterModel from '@services/model/tendbcluster/tendbcluster';
  import { getTendbClusterFlatList } from '@services/source/tendbcluster';

  import { DBTypes } from '@common/const';

  import CharacterSet from '../components/CharacterSet.vue';
  import ClearScreen from '../components/ClearScreen.vue';
  import ClusterTabs, { type ClusterItem } from '../components/ClusterTabs.vue';
  import ConsolePanel from '../components/console-panel/tendbcluster/Index.vue';
  import ExportData from '../components/ExportData.vue';
  import FontSetting from '../components/FontSetting.vue';
  import FullScreen from '../components/FullScreen.vue';
  import RoleSelect from '../components/RoleSelect.vue';
  import TimeZone from '../components/time-zone/Index.vue';
  import UsageHelp from '../components/usage-help/Index.vue';

  interface Props {
    dbType: DBTypes;
  }

  defineProps<Props>();

  const { t } = useI18n();
  const route = useRoute();

  const rootRef = ref();
  const clusterTabsRef = ref();
  const consolePanelRef = ref<InstanceType<typeof ConsolePanel>>();
  const clusterInfo = ref<ClusterItem>();
  const currentFontConfig = ref({
    fontSize: '12px',
    lineHeight: '20px',
  });
  const timezone = ref('+08:00');
  const charset = ref('default');
  const role = ref<'spider_slave' | 'spider_master'>('spider_slave');
  const isFullScreen = ref(false);
  const showUsageHelp = ref(false);

  /**
   *- 集群包含spider slave：可选spider_master 、spider_slave ；默认连接spider_slave
    - 集群不包含spider slave：连接spider_master ，不可选
   */
  const roleListConfig = [
    { label: 'Spider Master', value: 'spider_master' },
    { label: 'Spider Slave', value: 'spider_slave' },
  ];

  const roleList = ref<ComponentProps<typeof RoleSelect>['list']>([]);
  let clusterMap: Record<string, TendbClusterModel> = {};

  useRequest(getTendbClusterFlatList, {
    onSuccess(data) {
      clusterMap = data.reduce<typeof clusterMap>((acc, item) => {
        Object.assign(acc, {
          [item.id]: item,
        });
        return acc;
      }, {});

      if (route.query.clusterId) {
        const clusterInfo = clusterMap[Number(route.query.clusterId)];
        handleChangeCurrentCluster({
          bk_cloud_id: clusterInfo.bk_cloud_id,
          cluster_type: clusterInfo.cluster_type,
          id: clusterInfo.id,
          immute_domain: clusterInfo.master_domain,
          major_version: clusterInfo.major_version,
          name: clusterInfo.cluster_name,
          region: clusterInfo.region,
        });
      }
    },
  });

  const handleBeforeClose = (clusterId: number) =>
    new Promise<boolean>((resolve) => {
      const isInputed = consolePanelRef.value!.isInputed(clusterId);
      if (isInputed) {
        InfoBox({
          cancelText: t('取消'),
          confirmText: t('关闭'),
          content: t('关闭后，内容将不会再在保存，请谨慎操作！'),
          footerAlign: 'center',
          headerAlign: 'center',
          onCancel() {
            // 取消关闭走 resolve(false)：ClusterTabs 裸 await 该 Promise，reject 会变成未捕获的异常
            resolve(false);
          },
          onConfirm() {
            resolve(true);
          },
          title: t('确认关闭当前窗口？'),
        });
      } else {
        resolve(true);
      }
    });

  const handleShowClustersPanel = () => {
    clusterTabsRef.value!.showClustersPanel();
  };

  const handleClickClearScreen = (clusterId?: number) => {
    consolePanelRef.value!.clearCurrentScreen(clusterId as number);
  };

  const handleClickExport = () => {
    consolePanelRef.value!.export();
  };

  const handleChangeCurrentCluster = (data?: ClusterItem) => {
    clusterInfo.value = data;
    // 关闭最后一个页签时 ClusterTabs 会带 undefined 触发 change，此时回到空态
    if (!data) {
      return;
    }
    const isContainSpiderSlave = clusterMap[data.id]?.spider_slave?.length > 0;
    if (isContainSpiderSlave) {
      roleList.value = roleListConfig;
      role.value = 'spider_slave';
    } else {
      roleList.value = roleListConfig.slice(0, 1);
      role.value = 'spider_master';
    }
  };

  const handleChangeFontSize = (item: { fontSize: string; lineHeight: string }) => {
    currentFontConfig.value = item;
  };

  const handleClickFullScreen = () => {
    screenfull.toggle(rootRef.value);
    isFullScreen.value = !isFullScreen.value;
  };

  const checkFullScreen = () => {
    isFullScreen.value = screenfull.isFullscreen;
  };

  onMounted(() => {
    screenfull.on('change', checkFullScreen);
  });

  onBeforeUnmount(() => {
    screenfull.off('change', checkFullScreen);
  });
</script>
<style lang="less">
  .tendbcluster-webconsole {
    display: flex;
    height: calc(100% - 24px);
    font-size: 12px;
    color: #c4c6cc;
    background: #1a1a1a;
    transform: translate(0, 0);
    flex-direction: column;

    .top-main {
      display: flex;
      height: 40px;
      background: #2e2e2e;
      box-shadow: 0 2px 4px 0 #00000029;

      .use-help-selected {
        color: #699df4;
        background: #242424;
      }

      .using-help-wrap {
        position: fixed;
        top: 40px;
        right: 0;
        z-index: 99;
        height: calc(100% - 40px);
        background: transparent;
      }
    }

    .content-main {
      position: relative;
      height: 100%;

      .content-top {
        position: absolute;
        z-index: 10;
        display: flex;
        width: 100%;
        height: 32px;
        background: #242424;
        box-shadow: 0 2px 4px 0 #00000029;
        align-items: center;
        justify-content: space-between;

        .content-top-start {
          display: flex;
        }

        .content-top-end {
          display: flex;
        }

        .role-select-trigger {
          width: 108px;
        }
      }

      .console-panel-main {
        position: absolute;
        top: 32px;
        z-index: 1;
        height: calc(100% - 32px);
      }

      .placeholder-main {
        display: flex;
        width: 100%;
        height: 100%;
        font-size: 14px;
        color: #c4c6cc;
        justify-content: center;
        align-items: center;

        .warn-icon {
          margin-top: 3px;
          margin-right: 8px;
        }
      }
    }

    .operate-item {
      position: relative;
      display: flex;
      height: 40px;
      padding: 0 7px;
      align-items: center;

      &::after {
        position: absolute;
        top: 12px;
        right: 0;
        width: 1px;
        height: 16px;
        background: #45464d;
        content: '';
      }

      .operate-item-inner {
        display: flex;
        height: 28px;
        padding: 0 6px;
        cursor: pointer;
        align-items: center;
        justify-content: center;

        &:hover {
          background: #424242;
          border-radius: 2px;
        }

        .operate-icon {
          font-size: 16px;
        }

        .operate-title {
          margin-left: 5px;
        }
      }
    }

    .operate-item-last {
      display: flex;
      height: 40px;
      padding: 0 6px;
      cursor: pointer;
      align-items: center;

      .operate-icon {
        display: flex;
        height: 40px;
        font-size: 16px;
        align-items: center;

        .operate-icon-inner {
          display: flex;
          align-items: center;
          justify-content: center;
          width: 28px;
          height: 28px;

          &:hover {
            background: #424242;
            border-radius: 2px;
          }
        }
      }
    }
  }
</style>
