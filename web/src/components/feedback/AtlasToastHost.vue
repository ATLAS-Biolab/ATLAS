<template>
  <div class="atlas-toast-region" aria-live="polite">
    <article
      v-for="(item, index) in items"
      :key="item.id"
      class="atlas-toast"
      :class="[`atlas-toast--${item.variant}`, { 'atlas-toast--clickable': Boolean(item.onClick) }]"
      :data-frontmost="index === 0"
      :style="stackStyle(index)"
      @mouseenter="pause(item.id)"
      @mouseleave="resume(item.id)"
      @click="onSelect(item)"
    >
      <div class="atlas-toast__indicator" aria-hidden="true">
        <AtlasIcon :name="iconName(item.variant)" size="sm" />
      </div>
      <div class="atlas-toast__content">
        <div class="atlas-toast__title">{{ item.title }}</div>
        <div v-if="item.description" class="atlas-toast__description">{{ item.description }}</div>
      </div>
      <button class="atlas-toast__close" type="button" :aria-label="t('common.close')" @click.stop="dismiss(item.id)">
        <span aria-hidden="true">×</span>
      </button>
    </article>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { toastItems, useToast, type ToastRecord, type ToastVariant } from "@/composables/useToast";

const items = toastItems();
const { dismiss } = useToast();
const deadlines = new Map<number, number>();
const TIMEOUT = 4000;
let timer = 0;

const ICON_NAMES: Record<ToastVariant, string> = {
  default: "i-status-info",
  accent: "i-status-info",
  success: "i-status-success",
  warning: "i-status-warning",
  danger: "i-status-error",
};

function iconName(variant: ToastVariant) {
  return ICON_NAMES[variant];
}

function onSelect(item: ToastRecord) {
  if (!item.onClick) return;
  item.onClick();
  dismiss(item.id);
}

function stackStyle(index: number) {
  return {
    translate: `0 ${index * 12}px`,
    scale: String(1 - Math.min(index, 2) * 0.05),
    zIndex: String(items.length - index),
  };
}

function pause(id: number) {
  deadlines.set(id, Number.POSITIVE_INFINITY);
}

function resume(id: number) {
  deadlines.set(id, performance.now() + TIMEOUT);
}

function tick() {
  const now = performance.now();
  for (const item of [...items]) {
    const due = deadlines.get(item.id);
    if (due == null) deadlines.set(item.id, now + TIMEOUT);
    else if (due <= now) dismiss(item.id);
  }
  for (const id of [...deadlines.keys()]) {
    if (!items.some((item) => item.id === id)) deadlines.delete(id);
  }
}

onMounted(() => {
  timer = window.setInterval(tick, 200);
});

onBeforeUnmount(() => {
  window.clearInterval(timer);
});
</script>

<style scoped>
.atlas-toast--clickable {
  cursor: pointer;
}
</style>
