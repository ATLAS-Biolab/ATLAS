<script setup lang="ts">
import { ref } from "vue";
import AtlasPopover from "@/components/common/AtlasPopover.vue";

withDefaults(
  defineProps<{
    title: string;
    text?: string;
    href?: string;
  }>(),
  { text: "" },
);

const titleEl = ref<HTMLElement | null>(null);
const textEl = ref<HTMLElement | null>(null);

function overflows(el: HTMLElement | null) {
  if (!el) return false;
  if (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1) return true;
  // line-clamp 在部分浏览器里 scrollHeight 等于可见高度，展开一份副本再比。
  const clamp = getComputedStyle(el).getPropertyValue("-webkit-line-clamp");
  if (!clamp || clamp === "none" || el.clientWidth === 0) return false;
  const clone = el.cloneNode(true);
  if (!(clone instanceof HTMLElement)) return false;
  clone.style.position = "absolute";
  clone.style.visibility = "hidden";
  clone.style.pointerEvents = "none";
  clone.style.width = `${el.clientWidth}px`;
  clone.style.height = "auto";
  clone.style.maxHeight = "none";
  clone.style.overflow = "visible";
  clone.style.display = "block";
  clone.style.webkitLineClamp = "unset";
  el.parentElement?.appendChild(clone);
  const full = clone.scrollHeight;
  clone.remove();
  return full > el.clientHeight + 1;
}

function truncated() {
  return overflows(titleEl.value) || overflows(textEl.value);
}
</script>

<template>
  <AtlasPopover
    trigger="hover"
    side="bottom"
    align="start"
    :open-delay="80"
    :max-width="440"
    :gate="truncated"
  >
    <template #trigger>
      <a class="skill-card db-card" :href="href || undefined" target="_blank" rel="noopener">
        <h3 ref="titleEl">{{ title }}</h3>
        <div ref="textEl" class="sk-desc db-desc">{{ text }}</div>
      </a>
    </template>
    <div class="resource-card-preview">
      <h3>{{ title }}</h3>
      <p v-if="text">{{ text }}</p>
    </div>
  </AtlasPopover>
</template>

<style scoped>
.resource-card-preview h3 {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 630;
  line-height: 1.45;
  color: var(--ink);
  white-space: normal;
}

.resource-card-preview p {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--ink-2);
  white-space: normal;
}
</style>
