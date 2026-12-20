<template>
  <div class="atlas-table-root" :class="{ 'atlas-table-root--fill': fill }">
    <slot name="top" />
    <div v-if="loading" class="atlas-table-state">
      <slot name="loading">
        <p class="atlas-table-msg">{{ loadingText || t("common.loading") }}</p>
      </slot>
    </div>
    <div v-else-if="empty" class="atlas-table-state">
      <slot name="empty">
        <p class="atlas-table-msg">{{ emptyText || t("common.empty") }}</p>
      </slot>
    </div>
    <div v-else class="atlas-table-scroll">
      <table class="atlas-table data-table" :class="tableClass">
        <thead v-if="$slots.head">
          <slot name="head" />
        </thead>
        <tbody>
          <slot />
        </tbody>
      </table>
    </div>
    <div v-if="$slots.footer" class="atlas-table-footer">
      <slot name="footer" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { t } from "@/i18n";

withDefaults(
  defineProps<{
    /** 撑满父级 flex 容器并在内部滚动（表头吸顶）。 */
    fill?: boolean;
    loading?: boolean;
    empty?: boolean;
    loadingText?: string;
    emptyText?: string;
    tableClass?: string;
  }>(),
  {
    fill: false,
    loading: false,
    empty: false,
    loadingText: "",
    emptyText: "",
    tableClass: "",
  },
);
</script>
