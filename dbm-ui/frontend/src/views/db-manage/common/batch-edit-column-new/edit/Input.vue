<template>
  <DbInput
    v-bind="attrs"
    ref="inputRef"
    v-model.trim="modelValue"
    clearable />
</template>
<script setup lang="ts">
  const modelValue = defineModel<string>();

  const attrs = useAttrs();
</script>
