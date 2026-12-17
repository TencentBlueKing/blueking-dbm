<template>
  <DbInput
    v-bind="attrs"
    v-model="modelValue"
    :allow-empty-value="false"
    type="number" />
</template>

<script setup lang="ts">
  const modelValue = defineModel<number>();

  const attrs = useAttrs();
</script>
