<script setup lang="ts">
import { computed } from "vue";

const props = withDefaults(
  defineProps<{
    /** 一组骨架条的宽度。默认是正文占位的三行节奏，各处可以直接嵌。 */
    widths?: string[];
    /** 重复多少组。 */
    count?: number;
    /**
     * text：嵌在卡片或段落里。
     * fill：铺满父级，中间放一张内容页，适合整块内容还没出来的时候。
     */
    layout?: "text" | "fill";
    /** 有文案时作为 status 读出来；没有则对辅助技术隐藏。 */
    label?: string;
  }>(),
  {
    widths: () => ["72%", "100%", "54%"],
    count: 1,
    layout: "text",
    label: "",
  },
);

const groups = computed(() => (props.count > 0 ? props.count : 1));
</script>

<template>
  <div
    class="skeleton-loader"
    :class="{ 'skeleton-loader--fill': layout === 'fill' }"
    :role="label ? 'status' : undefined"
    :aria-label="label || undefined"
    :aria-hidden="label ? undefined : true"
  >
    <div
      :class="layout === 'fill' ? 'skeleton-loader__sheet' : 'skeleton-loader__inline'"
      aria-hidden="true"
    >
      <div v-for="group in groups" :key="group" class="skeleton-loader__group">
        <span v-for="(width, index) in widths" :key="index" :style="{ width }" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.skeleton-loader {
  user-select: none;
}
.skeleton-loader__inline {
  display: contents;
}
.skeleton-loader--fill {
  box-sizing: border-box;
  flex: 1;
  min-height: 0;
  height: 100%;
  overflow: auto;
  display: flex;
  justify-content: center;
  padding: 28px 24px 40px;
  background: var(--bg, #fff);
}
.skeleton-loader__sheet {
  width: min(100%, 720px);
  height: fit-content;
  display: flex;
  flex-direction: column;
  gap: 22px;
  padding: 36px 40px;
}
.skeleton-loader__group {
  position: relative;
  overflow: hidden;
  display: grid;
  gap: 10px;
  padding: 2px 0;
}
.skeleton-loader__group span {
  display: block;
  height: 10px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 16%, transparent);
}
.skeleton-loader__group::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    transparent 0%,
    color-mix(in srgb, var(--bg) 78%, #fff) 50%,
    transparent 100%
  );
  transform: translateX(-100%);
  animation: skeleton-loader-shine 1.6s ease-in-out infinite;
}
@keyframes skeleton-loader-shine {
  0% {
    transform: translateX(-100%);
  }
  100% {
    transform: translateX(100%);
  }
}
@media (prefers-reduced-motion: reduce) {
  .skeleton-loader__group::after {
    animation: none;
  }
}
</style>
