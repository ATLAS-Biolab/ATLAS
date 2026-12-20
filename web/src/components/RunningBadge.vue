<template>
  <span class="running-badge" :title="t('runtime.badge.running')" :aria-label="t('runtime.badge.running')">
    <i class="spin" aria-hidden="true" />
  </span>
</template>

<script setup lang="ts">
// 会话列表里的「这个会话正在跑」指示。徽标本身不含状态，
// 由调用方按 runtime store 决定是否渲染。
import { t } from "@/i18n";
</script>

<style scoped>
.running-badge {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 0.9rem;
  height: 0.9rem;
  color: var(--atlas-accent);
}
.spin {
  width: 0.62rem;
  height: 0.62rem;
  border: 1.5px solid color-mix(in srgb, currentColor 28%, transparent);
  border-top-color: currentColor;
  border-radius: 50%;
  animation: running-badge-spin 0.7s linear infinite;
}
@keyframes running-badge-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
