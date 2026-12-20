<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useAttrs, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";

defineOptions({ inheritAttrs: false });

withDefaults(
  defineProps<{
    placeholder?: string;
  }>(),
  { placeholder: "" },
);

const model = defineModel<string>({ default: "" });
const attrs = useAttrs();

const extraClass = computed(() => attrs.class);
const extraStyle = computed(() => attrs.style);
const inputAttrs = computed(() => {
  const rest: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class" || key === "style") continue;
    rest[key] = value;
  }
  return rest;
});

const fieldRef = ref<HTMLElement | null>(null);
const inputRef = ref<HTMLInputElement | null>(null);
const mirrorRef = ref<HTMLElement | null>(null);
const placeholderRef = ref<HTMLElement | null>(null);
const glowRef = ref<HTMLElement | null>(null);
const clearing = ref(false);
const composing = ref(false);
const mirrorText = ref("");
let frame = 0;
let generation = 0;

const hasValue = computed(() => model.value.length > 0);

function syncMirrorScroll() {
  const input = inputRef.value;
  const mirror = mirrorRef.value;
  if (!input || !mirror) return;
  mirror.scrollLeft = input.scrollLeft;
}

watch(
  model,
  (value) => {
    if (clearing.value) return;
    mirrorText.value = value.replace(/ /g, "\u00a0");
    void nextTick(syncMirrorScroll);
  },
  { immediate: true },
);

function cssNum(name: string, fallback: number): number {
  const el = fieldRef.value ?? document.documentElement;
  const value = parseFloat(getComputedStyle(el).getPropertyValue(name));
  return Number.isFinite(value) ? value : fallback;
}

function bezier(spec: string): (t: number) => number {
  const match = String(spec).match(/cubic-bezier\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)/);
  if (!match) return (time) => time;
  const [x1, y1, x2, y2] = match.slice(1).map(Number);
  const cx = 3 * x1;
  const bx = 3 * (x2 - x1) - cx;
  const ax = 1 - cx - bx;
  const cy = 3 * y1;
  const by = 3 * (y2 - y1) - cy;
  const ay = 1 - cy - by;
  return (time) => {
    if (time <= 0) return 0;
    if (time >= 1) return 1;
    let s = time;
    for (let i = 0; i < 8; i += 1) {
      const dx = ((ax * s + bx) * s + cx) * s - time;
      const slope = (3 * ax * s + 2 * bx) * s + cx;
      if (Math.abs(dx) < 1e-6 || slope === 0) break;
      s -= dx / slope;
    }
    return ((ay * s + by) * s + cy) * s;
  };
}

function isDarkTheme(): boolean {
  return document.documentElement.dataset.theme === "dark";
}

function buildGlow(text: string): string {
  const input = inputRef.value;
  const field = fieldRef.value;
  if (!input || !field) return "";
  const canvas = document.createElement("canvas").getContext("2d");
  if (!canvas) return "";
  canvas.font = getComputedStyle(input).font;
  const rgb = isDarkTheme() ? "255,255,255" : "0,0,0";
  const width = field.clientWidth || 280;
  const pad = parseFloat(getComputedStyle(input).paddingLeft);
  const padLeft = Number.isFinite(pad) ? pad : 0;
  const spread = cssNum("--glow-spread", 1.5);
  const layers: string[] = [];
  let cursor = 0;
  text.split(/(\s+)/).forEach((segment) => {
    const segmentWidth = canvas.measureText(segment).width;
    if (segment.trim()) {
      const center = padLeft + cursor + segmentWidth / 2;
      const half = Math.max(segmentWidth * 0.45, 8) * spread;
      (
        [
          [0, 0.8, 7, 0.22],
          [half * 0.45, 0.55, 8, 0.18],
          [-half * 0.4, 0.65, 6, 0.16],
          [half * 0.15, 0.9, 5, 0.14],
        ] as const
      ).forEach(([dx, radius, height, alpha]) => {
        const x = (((center + dx) / width) * 100).toFixed(2);
        layers.push(
          `radial-gradient(ellipse ${Math.max(half * radius, 2).toFixed(1)}px ${height}px at ${x}% 100%, rgba(${rgb},${alpha}), transparent)`,
        );
      });
    }
    cursor += segmentWidth;
  });
  return layers.join(", ");
}

function resetMotion() {
  cancelAnimationFrame(frame);
  clearing.value = false;
  for (const el of [mirrorRef.value, placeholderRef.value]) {
    if (el) el.style.cssText = "";
  }
  if (!model.value) mirrorText.value = "";
  const glow = glowRef.value;
  if (glow) {
    glow.style.opacity = "0";
    glow.style.background = "";
  }
}

function clearWithAnimation() {
  const input = inputRef.value;
  const mirror = mirrorRef.value;
  const placeholder = placeholderRef.value;
  const glow = glowRef.value;
  if (!input || !mirror || !placeholder || !glow || clearing.value || !model.value) return;
  const text = model.value.replace(/ /g, "\u00a0");
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    model.value = "";
    mirrorText.value = "";
    return;
  }
  const keepFocus = document.activeElement === input;
  const gen = ++generation;
  clearing.value = true;
  mirrorText.value = text;
  model.value = "";

  const total = cssNum("--clear-dur", 1000);
  const outDur = cssNum("--clear-out-dur", 400);
  const inDur = cssNum("--clear-in-dur", 400);
  const outFly = cssNum("--clear-out-fly", 12);
  const inFly = cssNum("--clear-in-fly", 12);
  const blur = cssNum("--clear-blur", 2);
  const delay = cssNum("--glow-delay", 50);
  const peakAt = cssNum("--glow-peak-at", 0.15);
  const glowOpacity = cssNum("--glow-opacity", 0.42);
  const style = getComputedStyle(fieldRef.value ?? document.documentElement);
  const easeOut = bezier(style.getPropertyValue("--clear-out-ease"));
  const easeIn = bezier(style.getPropertyValue("--clear-in-ease"));

  glow.style.background = buildGlow(text);
  glow.style.opacity = "0";
  placeholder.style.transform = `translateY(-${inFly}px)`;
  placeholder.style.opacity = "0.9";
  placeholder.style.filter = `blur(${blur}px)`;

  const started = performance.now();
  const tick = (now: number) => {
    if (gen !== generation) return;
    const elapsed = now - started;
    const out = easeOut(Math.min(1, elapsed / outDur));
    mirror.style.transform = `translateY(${(out * outFly).toFixed(1)}px)`;
    mirror.style.opacity = (1 - out).toFixed(3);
    mirror.style.filter = `blur(${(out * blur).toFixed(1)}px)`;

    const enter = easeIn(Math.min(1, elapsed / inDur));
    placeholder.style.transform = `translateY(${(-inFly + enter * inFly).toFixed(1)}px)`;
    placeholder.style.opacity = (0.9 + enter * 0.1).toFixed(3);
    placeholder.style.filter = `blur(${(blur - enter * blur).toFixed(1)}px)`;

    let glowLevel = 0;
    if (elapsed > delay) {
      const progress = Math.min(1, (elapsed - delay) / Math.max(1, total - delay));
      glowLevel = progress < peakAt ? progress / peakAt : 1 - (progress - peakAt) / (1 - peakAt);
    }
    glow.style.opacity = (glowLevel * glowOpacity).toFixed(3);

    if (elapsed < total) {
      frame = requestAnimationFrame(tick);
      return;
    }
    resetMotion();
    if (keepFocus) requestAnimationFrame(() => input.focus({ preventScroll: true }));
  };
  tick(started);
}

function onInput() {
  if (!clearing.value) return;
  generation += 1;
  resetMotion();
}

function onCompositionStart() {
  composing.value = true;
}

function onCompositionEnd(event: CompositionEvent) {
  const pending = (event.target as HTMLInputElement).value.length > 0 && model.value.length === 0;
  composing.value = pending;
  if (pending) void nextTick(() => {
    composing.value = false;
  });
}

onUnmounted(() => {
  generation += 1;
  cancelAnimationFrame(frame);
});
</script>

<template>
  <label class="atlas-search" :class="extraClass" :style="extraStyle">
    <AtlasIcon name="i-search" size="sm" />
    <span
      ref="fieldRef"
      class="t-clear"
      :class="{ 'has-value': hasValue, 'is-clearing': clearing, 'is-composing': composing }"
    >
      <input
        ref="inputRef"
        v-model="model"
        type="search"
        :placeholder="placeholder"
        autocomplete="off"
        v-bind="inputAttrs"
        @input="onInput"
        @scroll="syncMirrorScroll"
        @compositionstart="onCompositionStart"
        @compositionend="onCompositionEnd"
      />
      <span ref="mirrorRef" class="t-clear-mirror" aria-hidden="true">{{ mirrorText }}</span>
      <span ref="placeholderRef" class="t-clear-placeholder" aria-hidden="true">{{ placeholder }}</span>
      <span ref="glowRef" class="t-clear-glow" aria-hidden="true" />
    </span>
    <button
      v-if="hasValue || clearing"
      type="button"
      class="t-clear-btn"
      :aria-label="t('common.clearField')"
      @pointerdown.prevent
      @click="clearWithAnimation"
    >
      <AtlasIcon name="i-x" size="sm" />
    </button>
  </label>
</template>

<style scoped>
.t-clear {
  --clear-dur: 1000ms;
  --clear-out-dur: 400ms;
  --clear-in-dur: 400ms;
  --clear-out-fly: 12px;
  --clear-in-fly: 12px;
  --clear-out-ease: cubic-bezier(0.22, 1, 0.36, 1);
  --clear-in-ease: cubic-bezier(0.22, 1, 0.36, 1);
  --clear-blur: 2px;
  --glow-delay: 50ms;
  --glow-peak-at: 0.15;
  --glow-opacity: 0.42;
  --glow-spread: 1.5;
  position: relative;
  flex: 1;
  min-width: 0;
  height: 100%;
  overflow: hidden;
}
.t-clear > input {
  width: 100%;
  height: 100%;
  position: relative;
  z-index: 1;
}
.t-clear-mirror,
.t-clear-placeholder {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  pointer-events: none;
  white-space: nowrap;
  overflow: hidden;
  z-index: 2;
  font: inherit;
  font-size: 14px;
}
.t-clear-mirror {
  opacity: 0;
  color: var(--ink);
}
.t-clear.has-value .t-clear-mirror,
.t-clear.is-clearing .t-clear-mirror {
  opacity: 1;
}
.t-clear-placeholder {
  color: var(--muted);
}
.t-clear.has-value .t-clear-placeholder,
.t-clear.is-composing .t-clear-placeholder {
  opacity: 0;
}
.t-clear.has-value > input,
.t-clear.is-clearing > input {
  -webkit-text-fill-color: transparent;
  caret-color: var(--ink);
}
.t-clear > input::placeholder {
  color: transparent;
}
.t-clear-glow {
  position: absolute;
  inset: 0;
  pointer-events: none;
  opacity: 0;
  z-index: 3;
  mix-blend-mode: multiply;
}
:global([data-theme="dark"]) .t-clear {
  --glow-opacity: 0.85;
}
:global([data-theme="dark"]) .t-clear-glow {
  mix-blend-mode: screen;
}
.t-clear-btn {
  flex: none;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  margin-right: -4px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.t-clear-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}
@media (prefers-reduced-motion: reduce) {
  .t-clear-glow {
    opacity: 0 !important;
  }
}
</style>
