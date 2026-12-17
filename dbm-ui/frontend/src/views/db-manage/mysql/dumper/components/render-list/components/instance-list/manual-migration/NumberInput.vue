<template>
  <DbInput
    v-model="moduleValue"
    :allow-empty-value="false"
    type="number">
    <template #prefix>
      <span>-</span>
    </template>
    <template #suffix>
      <span>+</span>
    </template>
  </DbInput>
</template>
<script setup lang="ts">
  const moduleValue = defineModel<string>();
</script>
