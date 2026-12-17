<template>
  <DbInput
    ref="inputRef"
    v-model.trim="modelValue" />
</template>
<script setup lang="ts">
  const modelValue = defineModel<string>({
    default: '',
  });

  const inputRef = ref();

  onMounted(() => {
    inputRef.value?.focus();
  });
</script>
