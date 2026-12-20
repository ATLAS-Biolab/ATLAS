<script setup lang="ts">
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import { t } from "@/i18n";
</script>

<template>
  <SkeletonLoader layout="fill" :count="6" :label="t('common.loading')" />
</template>
