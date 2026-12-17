<template>
  <DbFormItem
    class="notification-setting-channel-item"
    :label="t('通知渠道')"
    property="channels"
    required
    :rules="channelsRules">
    <BkLoading :loading="fetchLoading">
      <div class="channel-content">
        <div
          v-for="item in channelList"
          :key="item.type"
          class="channel-item mr-32">
          <BkCheckbox v-model="item.checked">
            <div class="checkbox-item">
              <img
                class="mr-4"
                height="20"
                :src="`data:image/png;base64,${item.icon}`"
                width="20" />
              {{ item.label }}
            </div>
          </BkCheckbox>
          <DbInput
            v-if="InputMessageTypes.includes(item.type) && item.checked"
            v-model.trim="item.inputValue"
            class="ml-16"
            clearable
            :placeholder="t('请输入群 ID')"
            style="width: 240px" />
        </div>
      </div>
    </BkLoading>
  </DbFormItem>
</template>

<script setup lang="ts">
  import _ from 'lodash';
  import type { UnwrapRef } from 'vue';
  import { useI18n } from 'vue-i18n';
  import { useRequest } from 'vue-request';

  import { getAlarmGroupNotifyList } from '@services/source/monitorNoticeGroup';

  import { InputMessageTypes, MessageTypes } from '@common/const';

  interface Props {
    data: Record<string, boolean | string>;
  }

  interface Exposes {
    getValue: () => Props['data'];
  }

  const props = defineProps<Props>();

  const { t } = useI18n();

  const channelsRules = [
    {
      message: t('请输入群 ID'),
      required: true,
      validator() {
        // 消息类型为输入框的有勾选，需校验
        const inputMessageTypeMap = Object.fromEntries(InputMessageTypes.map((inputTypeItem) => [inputTypeItem, true]));
        return channelList.value.every((channelItem) => {
          if (inputMessageTypeMap[channelItem.type] && channelItem.checked) {
            return !!channelItem.inputValue;
          }
          return true;
        });
      },
    },
  ];

  const channelList = ref<
    {
      checked: boolean;
      icon: string;
      inputValue: string;
      label: string;
      type: string;
    }[]
  >([]);

  const { data: alarmGroupNotifyList, loading: fetchLoading } = useRequest(getAlarmGroupNotifyList);

  watch(
    () => [props.data, alarmGroupNotifyList.value],
    () => {
      if (alarmGroupNotifyList.value) {
        channelList.value = alarmGroupNotifyList.value.reduce<UnwrapRef<typeof channelList>>((prev, notifyItem) => {
          // 消息类型有开启才展示
          if (
            notifyItem.is_active &&
            ![MessageTypes.SMS, MessageTypes.VOICE].includes(notifyItem.type as MessageTypes)
          ) {
            // 结合历史配置数据进行回显
            const isExist = _.has(props.data, notifyItem.type);
            const channelItem = InputMessageTypes.includes(notifyItem.type)
              ? {
                  checked: isExist && props.data[notifyItem.type] ? true : false,
                  inputValue: isExist ? (props.data[notifyItem.type] as string) : '',
                }
              : {
                  checked: isExist ? (props.data[notifyItem.type] as boolean) : false,
                  inputValue: '',
                };

            // 浅拷贝后合并，避免往 useRequest 缓存的接口返回对象上写 checked / inputValue
            return prev.concat({ ...notifyItem, ...channelItem });
          }
          return prev;
        }, []);
      }
    },
  );

  defineExpose<Exposes>({
    getValue() {
      // 未展示的渠道（未激活 / 短信 / 语音）沿用历史配置原值，避免保存时被静默丢弃
      return Object.assign(
        {},
        props.data,
        Object.fromEntries(
          channelList.value.map((channelItem) => {
            if (InputMessageTypes.includes(channelItem.type)) {
              // 取消勾选要提交空值，否则重新加载时会按非空值再次勾上
              return [channelItem.type, channelItem.checked ? channelItem.inputValue : ''];
            } else {
              return [channelItem.type, channelItem.checked];
            }
          }),
        ),
      );
    },
  });
</script>

<style lang="less">
  .notification-setting-channel-item {
    .channel-content {
      display: flex;
      flex-wrap: wrap;

      .channel-item {
        display: flex;
        align-items: center;

        .checkbox-item {
          display: flex;
          align-items: center;
        }
      }
    }
  }
</style>
