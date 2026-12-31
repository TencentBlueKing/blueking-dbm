<template>
  <TableColumn
    col-key="model"
    :min-width="400"
    :title="title">
    <template #default="{ row }: { row: ResourceSpecModel }">
      <BkPopover
        disable-outside-click
        :max-width="600"
        placement="top"
        :popover-delay="[200, 100]"
        theme="light">
        <template #content>
          <div class="resource-machine-info-tips">
            <template v-if="row.cpu.min > 0 && row.device_class.length === 0">
              <strong>CPU: </strong>
              <div class="resource-machine-info-values mb-10">
                <DbTag disable-tooltips> {{ `${row.cpu.min} ~ ${row.cpu.max}` }} {{ t('核') }} </DbTag>
              </div>
              <strong>{{ t('内存') }}: </strong>
              <div class="resource-machine-info-values mb-10">
                <DbTag disable-tooltips>{{ `${row.mem.min} ~ ${row.mem.max}` }} G</DbTag>
              </div>
            </template>
            <template v-if="row.device_class.length > 0">
              <strong>{{ t('机型') }}: </strong>
              <div class="resource-machine-info-values mb-10">
                <DbTag
                  v-for="(item, index) in row.device_class"
                  :key="index"
                  class="mb-4"
                  disable-tooltips>
                  {{ item }}
                </DbTag>
              </div>
            </template>
            <strong>{{ t('数据盘') }}: </strong>
            <div class="resource-machine-info-values">
              <template v-if="row.storage_spec.length > 0">
                <p
                  v-for="(item, index) in row.storage_spec"
                  :key="index">
                  <DbTag
                    class="mb-4"
                    disable-tooltips>
                    {{
                      `(${t('挂载点')}: ${item.mount_point}, ${t('最小容量')}: ${item.min} G, ${t('最大容量')}: ${item.max} G, ${deviceClassDisplayMap[item.type as DeviceClass]})`
                    }}
                  </DbTag>
                </p>
              </template>
              <span v-else>--</span>
            </div>
          </div>
        </template>
        <div class="machine-info text-overflow">
          <template v-if="row.cpu.min > 0 && row.device_class.length === 0">
            <DbTag
              class="machine-info-cpu"
              disable-tooltips>
              CPU = {{ `${row.cpu.min} ~ ${row.cpu.max}` }} {{ t('核') }}
            </DbTag>
            <DbTag
              class="machine-info-condition"
              disable-tooltips
              theme="info">
              AND
            </DbTag>
            <DbTag
              class="machine-info-mem"
              disable-tooltips>
              {{ t('内存') }} = {{ `${row.mem.min} ~ ${row.mem.max}` }} G
            </DbTag>
            <DbTag
              class="machine-info-condition"
              disable-tooltips
              theme="info">
              AND
            </DbTag>
          </template>
          <template v-if="row.device_class.length > 0">
            <DbTag
              class="machine-info-device"
              disable-tooltips>
              {{ t('机型') }} = {{ row.device_class.join(',') }}
            </DbTag>
            <DbTag
              class="machine-info-condition"
              disable-tooltips
              theme="info">
              AND
            </DbTag>
          </template>
          <DbTag
            class="machine-info-storage"
            disable-tooltips>
            {{ t('数据盘') }} =
            <template v-if="row.storage_spec.length > 0">
              <span
                v-for="(item, index) in row.storage_spec"
                :key="index">
                {{
                  `(${t('挂载点')}: ${item.mount_point}, ${t('最小容量')}: ${item.min} G, ${t('最大容量')}: ${item.max} G, ${deviceClassDisplayMap[item.type as DeviceClass]})`
                }}
              </span>
            </template>
            <span v-else>--</span>
          </DbTag>
        </div>
      </BkPopover>
    </template>
  </TableColumn>
</template>

<script setup lang="ts">
  import { useI18n } from 'vue-i18n';

  import type ResourceSpecModel from '@services/model/resource-spec/resourceSpec';

  import { DeviceClass, deviceClassDisplayMap } from '@common/const';

  interface Props {
    title: string;
  }

  defineProps<Props>();

  const { t } = useI18n();
</script>

<style lang="less">
  .resource-machine-info-tips {
    min-width: 280px;
    padding: 9px 0 0;
    color: #63656e;

    .resource-machine-info-values {
      margin: 6px 0;
    }
  }
</style>
