<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import i18n from "@/i18n";

const props = withDefaults(
  defineProps<{
    /** 选项个数。中间项用 v-if 拿掉时，这里要传实际渲染的数量。 */
    count: number;
    /** 当前选中项下标，从 0 开始。 */
    index: number;
    label?: string;
  }>(),
  { label: "" },
);

const root = ref<HTMLElement | null>(null);
const placing = ref(true);
let observer: ResizeObserver | null = null;
let lastEach = "";
let lastThumbWidth = "";
let lastThumbX = "";

const safeCount = computed(() => (props.count > 0 ? props.count : 1));
const safeIndex = computed(() =>
  Number.isFinite(props.index) && props.index > 0 ? props.index : 0,
);

function placeThumb() {
  const el = root.value;
  if (!el) return;
  const buttons = [...el.children].filter(
    (node): node is HTMLButtonElement => node instanceof HTMLButtonElement,
  );
  if (!buttons.length) return;
  const fill = el.classList.contains("atlas-pill-switch--fill");
  if (fill) {
    if (lastEach !== "") {
      for (const button of buttons) button.style.width = "";
      lastEach = "";
    }
  } else {
    // 先按内容量宽，再拉成等宽；父级比内容窄时均分，避免轨道被拉出空白。
    for (const button of buttons) button.style.width = "max-content";
    const widest = Math.max(...buttons.map((button) => button.offsetWidth));
    const parentWidth = el.parentElement?.clientWidth ?? 0;
    const each =
      parentWidth > 0 && widest * buttons.length > parentWidth
        ? Math.floor(parentWidth / buttons.length)
        : widest;
    const widthVal = `${each}px`;
    lastEach = widthVal;
    for (const button of buttons) button.style.width = widthVal;
  }
  const index = Math.min(safeIndex.value, buttons.length - 1);
  const button = buttons[index];
  if (!button) return;
  const thumbWidth = `${button.offsetWidth}px`;
  const thumbX = `${button.offsetLeft}px`;
  if (thumbWidth !== lastThumbWidth) {
    lastThumbWidth = thumbWidth;
    el.style.setProperty("--thumb-width", thumbWidth);
  }
  if (thumbX !== lastThumbX) {
    lastThumbX = thumbX;
    el.style.setProperty("--thumb-x", thumbX);
  }
}

onMounted(() => {
  placeThumb();
  requestAnimationFrame(() => {
    placing.value = false;
  });
  if (typeof ResizeObserver !== "undefined" && root.value) {
    let lastParentWidth = root.value.parentElement?.clientWidth ?? -1;
    let lastRootWidth = root.value.offsetWidth;
    observer = new ResizeObserver(() => {
      const el = root.value;
      if (!el) return;
      const pw = el.parentElement?.clientWidth ?? -1;
      const rw = el.offsetWidth;
      if (pw === lastParentWidth && rw === lastRootWidth) return;
      lastParentWidth = pw;
      lastRootWidth = rw;
      placeThumb();
      lastRootWidth = el.offsetWidth;
    });
    observer.observe(root.value);
    if (root.value.parentElement) {
      observer.observe(root.value.parentElement);
    }
  }
});

onUnmounted(() => observer?.disconnect());

watch([safeIndex, safeCount, () => i18n.global.locale.value], () => {
  void nextTick(placeThumb);
});
</script>

<template>
  <div
    ref="root"
    class="atlas-pill-switch"
    :class="{ 'is-placing': placing }"
    role="tablist"
    :aria-label="label || undefined"
  >
    <span class="atlas-pill-switch-thumb" aria-hidden="true" />
    <slot />
  </div>
</template>
