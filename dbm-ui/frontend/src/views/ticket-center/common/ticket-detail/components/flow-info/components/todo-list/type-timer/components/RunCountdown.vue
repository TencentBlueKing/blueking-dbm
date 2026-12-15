<template>
  <span>{{ timeInterval < 1 ? '0s' : getCostTimeDisplay(timeInterval) }}</span>
</template>
<script setup lang="ts">
  import dayjs from 'dayjs';

  import { getCostTimeDisplay } from '@utils';

  import { useTimeoutPoll } from '@vueuse/core';

  const modelValue = defineModel<string>();

  const getTimeInterval = () => dayjs(modelValue.value).diff(dayjs(), 'second');

  const timeInterval = ref(getTimeInterval());

  // 每秒按 modelValue 重新计算剩余时间；useTimeoutPoll 在回调里直接 pause 即可停止，卸载时自动停止
  const { pause, resume } = useTimeoutPoll(
    () => {
      timeInterval.value = getTimeInterval();
      if (timeInterval.value <= 0) {
        pause();
      }
    },
    1000,
    {
      immediate: true,
    },
  );

  // 修改定时后流程轮询会带回新的 trigger_time，需要按新值重新倒计时
  watch(modelValue, () => {
    timeInterval.value = getTimeInterval();
    if (timeInterval.value > 0) {
      resume();
    }
  });
</script>
