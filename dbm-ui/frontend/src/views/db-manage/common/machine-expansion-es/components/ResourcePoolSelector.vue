<template>
  <div class="es-cluster-expansion-resource-pool-selector">
    <BkLoading :loading="recommendSpecLoading">
      <div class="form-block">
        <div class="form-block-item">
          <div class="form-block-title">
            {{ t('xx节点规格', { name: data.label.toLocaleLowerCase() }) }}
            <span class="required-flag">*</span>
          </div>
          <DbSelect
            :loading="isResourceSpecLoading"
            :model-value="specId"
            @change="handleSpecChange">
            <DbOption
              v-for="item in resourceSpecList?.results"
              :key="item.spec_id"
              :label="item.spec_name"
              :value="item.spec_id">
              <SpecDetailPopover
                :data="item"
                placement="right">
                <div style="display: flex; width: 100%; align-items: center">
                  <div>{{ item.spec_name }}</div>
                  <DbTag style="margin-left: auto">{{ specCountMap[item.spec_id] }}</DbTag>
                </div>
              </SpecDetailPopover>
            </DbOption>
          </DbSelect>
        </div>
        <div class="form-block-item">
          <div class="form-block-title">
            {{ t('资源标签') }}
            <span class="required-flag">*</span>
          </div>
          <ResourceTagSelector
            v-model="tagList"
            @change="handleResourceTagChange" />
        </div>
        <div class="form-block-item">
          <div class="form-block-title">
            <I18nT
              keypath="扩容数量（当前n台）"
              scope="global">
              {{ originalHostNums }}
            </I18nT>
            <span class="required-flag">*</span>
          </div>
          <DbInput
            :allow-empty-value="false"
            :min="0"
            :model-value="machinePairCnt"
            type="number"
            @change="handleMachinePairCntChange" />
        </div>
      </div>
    </BkLoading>
    <div
      v-if="estimateCapacity > 0"
      class="disk-tips mb-16">
      <I18nT
        keypath="当前容量：nG"
        scope="global"
        tag="span">
        <span style="font-weight: bolder">{{ data.totalDisk }}</span>
      </I18nT>
      ，
      <I18nT
        keypath="扩容后预估：nG"
        scope="global"
        tag="span">
        <span style="font-weight: bolder">{{ estimateCapacity + data.totalDisk }}</span>
      </I18nT>
    </div>
  </div>
</template>
<script setup lang="ts">
  import _ from 'lodash';
  import { computed, ref, shallowRef } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getSpecResourceCount } from '@services/source/dbresourceResource';
  import { fetchRecommendSpec, getResourceSpecList } from '@services/source/dbresourceSpec';

  import SpecDetailPopover from '@components/spec-detail-popover/Index.vue';

  import ResourceTagSelector from '@views/db-manage/common/apply-items/ResourceTagSelector.vue';

  import type { TExpansionNode } from '../Index.vue';

  interface Props {
    cloudInfo: {
      id: number;
      name: string;
    };
    data: TExpansionNode;
  }

  const props = defineProps<Props>();

  const resourceSpec = defineModel<TExpansionNode['resourceSpec']>('resourceSpec', {
    required: true,
  });

  const expansionDisk = defineModel<TExpansionNode['expansionDisk']>('expansionDisk', {
    required: true,
  });

  const { t } = useI18n();

  const getTagList = () => {
    const { label_names: labelNames, labels } = props.data.resourceSpec;

    return labels.map((labelId, index) => ({
      id: labelId,
      value: labelNames[index],
    }));
  };

  const specId = ref(props.data.resourceSpec.spec_id);
  const machinePairCnt = ref(props.data.resourceSpec.count || '');
  const tagList = ref(getTagList());
  const specCountMap = shallowRef<Record<number, number>>({});

  const originalHostNums = computed(() => props.data.originalHostList.length);

  // 选中的规格
  const currentSelectSpec = computed(() =>
    _.find(resourceSpecList.value?.results, (item) => item.spec_id === specId.value),
  );

  // 资源池预估容量
  const estimateCapacity = computed(() => {
    if (Number(machinePairCnt.value) < 1 || !currentSelectSpec.value) {
      return 0;
    }

    const storage = currentSelectSpec.value.storage_spec.reduce((result, item) => result + item.min, 0);
    return storage * Number(machinePairCnt.value);
  });

  const triggerChange = () => {
    const count = Number(machinePairCnt.value);
    resourceSpec.value = {
      count,
      instance_num: currentSelectSpec.value ? (currentSelectSpec.value.instance_num as number) : 0,
      label_names: tagList.value.map((item) => item.value),
      labels: tagList.value.map((item) => item.id),
      spec_id: specId.value,
    };
    expansionDisk.value = count ? estimateCapacity.value : 0;
  };

  const { run: fetchSpecResourceCount } = useRequest(getSpecResourceCount, {
    manual: true,
    onSuccess(data) {
      specCountMap.value = data;
    },
  });

  const { data: resourceSpecList, loading: isResourceSpecLoading } = useRequest(getResourceSpecList, {
    defaultParams: [
      {
        biz_ids: `${window.PROJECT_CONFIG.BIZ_ID}`,
        limit: -1,
        spec_cluster_type: props.data.specClusterType,
        spec_machine_type: props.data.specMachineType,
      },
    ],
    onSuccess(data) {
      if (specId.value) {
        triggerChange();
      }
      fetchSpecResourceCount({
        bk_biz_id: window.PROJECT_CONFIG.BIZ_ID,
        bk_cloud_id: props.cloudInfo.id,
        spec_ids: data.results.map((item) => item.spec_id),
      });
    },
  });

  // 推荐规格
  const { loading: recommendSpecLoading } = useRequest(fetchRecommendSpec, {
    defaultParams: [
      {
        cluster_id: props.data.clusterId,
        role: props.data.role,
      },
    ],
    onSuccess(recommendSpecList) {
      if (recommendSpecList.length > 0) {
        specId.value = recommendSpecList[0].spec_id;
        // 与规格列表并行请求，晚于规格列表返回时也要同步 resourceSpec 与预估容量
        triggerChange();
      }
    },
  });

  const handleSpecChange = (value: number) => {
    specId.value = value;
    triggerChange();
  };

  const handleMachinePairCntChange = (value: number) => {
    machinePairCnt.value = value;
    triggerChange();
  };

  const handleResourceTagChange = () => {
    triggerChange();
  };
</script>
<style lang="less">
  .es-cluster-expansion-resource-pool-selector {
    font-size: 12px;

    .form-block {
      display: flex;
      flex-wrap: wrap;

      .form-block-title {
        margin-bottom: 6px;
        line-height: 20px;

        .required-flag {
          color: #ea3636;
        }
      }

      .form-block-item {
        width: 50%;
        margin-bottom: 24px;

        &:nth-child(odd) {
          padding-right: 16px;
        }

        &:nth-child(even) {
          padding-left: 16px;
        }
      }
    }

    .disk-tips {
      color: #63656e;
    }
  }
</style>
