<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from "vue";

/**
 * 从触发器矩形平滑展开到菜单的最终尺寸。
 * contentReady 为 false 时先不播，避免先收到半截再补一次高度。
 */
const open = defineModel<boolean>("open", { default: false });
const props = withDefaults(defineProps<{ contentReady?: boolean }>(), { contentReady: true });

const anchor = ref<HTMLElement | null>(null);
const shell = ref<HTMLElement | null>(null);
const content = ref<HTMLElement | null>(null);
const present = ref(false);

const EASE = "cubic-bezier(0.32, 0.72, 0, 1)";
const OPEN_MS = 480;
const GROW_MS = 280;
const CLOSE_MS = 360;

let generation = 0;
let settling = false;
let resizeAfter = false;
let shellAnim: Animation | null = null;
let contentAnim: Animation | null = null;
const mutations = new MutationObserver(() => {
  if (settling || shellAnim?.playState === "running" || shellAnim?.pending) {
    resizeAfter = true;
    return;
  }
  syncToTrigger();
});

interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

function reducedMotion(): boolean {
  return (
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function triggerBox(): Box | null {
  const el = anchor.value?.querySelector("button") ?? anchor.value;
  if (!el) return null;
  const rect = el.getBoundingClientRect();
  return { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
}

function targetBox(from: Box, contentHeight: number): Box {
  const margin = 10;
  const width = Math.min(640, window.innerWidth - margin * 2);
  const maxHeight = Math.min(Math.round(window.innerHeight * 0.72), 640);
  let left = from.left;
  if (left + width > window.innerWidth - margin) {
    left = Math.max(margin, window.innerWidth - margin - width);
  }
  const spaceAbove = from.top - margin;
  const spaceBelow = window.innerHeight - (from.top + from.height) - margin;
  const openUp = spaceAbove >= spaceBelow;
  const room = Math.max(120, (openUp ? spaceAbove : spaceBelow) - 8);
  const height = Math.min(maxHeight, room, Math.max(contentHeight, from.height));
  const top = openUp
    ? Math.max(margin, from.top - 8 - height)
    : Math.min(from.top + from.height + 8, window.innerHeight - margin - height);
  return { left, top, width, height };
}

function applyBox(box: Box) {
  const el = shell.value;
  if (!el) return;
  el.style.left = `${box.left}px`;
  el.style.top = `${box.top}px`;
  el.style.width = `${box.width}px`;
  el.style.height = `${box.height}px`;
}

function keyframe(box: Box, radius: string): Keyframe {
  return {
    left: `${box.left}px`,
    top: `${box.top}px`,
    width: `${box.width}px`,
    height: `${box.height}px`,
    borderRadius: radius,
  };
}

function contentHeight(): number {
  const inner = content.value;
  const shellEl = shell.value;
  if (!inner || !shellEl) return 0;
  // 外壳高度还在动画里时，子元素若是 height:100% 会被压扁，量出来的就是半截。
  const saved: Array<[HTMLElement, string, string]> = [];
  const touch = (el: HTMLElement, prop: string, next: string) => {
    saved.push([el, prop, el.style.getPropertyValue(prop)]);
    el.style.setProperty(prop, next);
  };
  touch(shellEl, "height", "auto");
  touch(shellEl, "overflow", "visible");
  touch(inner, "height", "auto");
  const height = Math.ceil(inner.scrollHeight);
  for (const [el, prop, value] of saved) {
    if (value) el.style.setProperty(prop, value);
    else el.style.removeProperty(prop);
  }
  return height;
}

function canAnimate(): boolean {
  return (
    !reducedMotion() &&
    typeof HTMLElement !== "undefined" &&
    typeof HTMLElement.prototype.animate === "function" &&
    !("happyDOM" in window)
  );
}

function play(el: HTMLElement, frames: Keyframe[], duration: number) {
  shellAnim?.cancel();
  if (!canAnimate()) return null;
  shellAnim = el.animate(frames, { duration, easing: EASE, fill: "forwards" });
  return shellAnim;
}

async function settle(anim: Animation | null, box: Box, token: number): Promise<boolean> {
  const el = shell.value;
  if (!el || token !== generation) return false;
  if (!anim) {
    applyBox(box);
    el.style.borderRadius = "16px";
    return true;
  }
  try {
    await anim.finished;
  } catch {
    return false;
  }
  if (token !== generation || !shell.value) return false;
  applyBox(box);
  shell.value.style.borderRadius = "16px";
  if (shellAnim === anim) anim.cancel();
  return true;
}

function revealContent(duration: number) {
  const inner = content.value;
  if (!inner) return;
  contentAnim?.cancel();
  if (!canAnimate()) {
    inner.style.opacity = "1";
    inner.style.filter = "none";
    inner.style.transform = "";
    return;
  }
  inner.style.opacity = "1";
  inner.style.filter = "none";
  inner.style.transform = "";
  contentAnim = inner.animate(
    [
      { opacity: 0, filter: "blur(8px)", transform: "translateY(6px)" },
      { opacity: 1, filter: "blur(0px)", transform: "translateY(0px)" },
    ],
    { duration, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "forwards" },
  );
  const anim = contentAnim;
  void anim.finished
    .then(() => {
      if (contentAnim !== anim) return;
      inner.style.opacity = "1";
      inner.style.filter = "none";
      inner.style.transform = "";
      anim.cancel();
    })
    .catch(() => {});
}

async function grow(fromTrigger: Box, token: number) {
  const el = shell.value;
  if (!el || token !== generation) return;
  const next = targetBox(fromTrigger, contentHeight());
  const current = el.getBoundingClientRect();
  const start: Box = {
    left: current.left,
    top: current.top,
    width: current.width,
    height: current.height,
  };
  if (Math.abs(start.height - next.height) < 2 && Math.abs(start.top - next.top) < 2) {
    applyBox(next);
    return;
  }
  const anim = play(el, [keyframe(start, "16px"), { ...keyframe(next, "16px"), easing: EASE }], GROW_MS);
  await settle(anim, next, token);
  if (resizeAfter && token === generation && open.value) {
    resizeAfter = false;
    await grow(fromTrigger, token);
  }
}

function whenContentReady(token: number): Promise<void> {
  if (props.contentReady || token !== generation) return Promise.resolve();
  return new Promise((resolve) => {
    const stop = watch(
      () => props.contentReady,
      (ready) => {
        if (ready || token !== generation) {
          stop();
          resolve();
        }
      },
    );
  });
}

async function playOpen() {
  const token = ++generation;
  settling = true;
  present.value = true;
  try {
    await nextTick();
    await whenContentReady(token);
    await nextTick();
    if (token !== generation) return;
    const from = triggerBox();
    const el = shell.value;
    const inner = content.value;
    if (!from || !el) return;
    el.style.width = `${Math.min(640, window.innerWidth - 20)}px`;
    resizeAfter = false;
    const to = targetBox(from, contentHeight());
    applyBox(from);
    el.style.borderRadius = "8px";
    if (inner) inner.style.opacity = "0";
    el.dataset.ready = "true";
    if (reducedMotion()) {
      applyBox(to);
      el.style.borderRadius = "16px";
      if (inner) inner.style.opacity = "1";
      return;
    }
    revealContent(OPEN_MS);
    const anim = play(el, [keyframe(from, "8px"), keyframe(to, "16px")], OPEN_MS);
    await settle(anim, to, token);
  } finally {
    if (token === generation) {
      settling = false;
      resizeAfter = false;
    }
  }
}

async function playClose() {
  const token = ++generation;
  const el = shell.value;
  const inner = content.value;
  const from = triggerBox();
  if (!el || !from || reducedMotion()) {
    present.value = false;
    return;
  }
  contentAnim?.cancel();
  const current = el.getBoundingClientRect();
  const start: Box = {
    left: current.left,
    top: current.top,
    width: current.width,
    height: current.height,
  };
  applyBox(start);
  el.style.borderRadius = "16px";
  if (inner) {
    inner.style.opacity = "0";
    inner.style.filter = "none";
    inner.style.transform = "";
  }
  const anim = play(el, [keyframe(start, "16px"), { ...keyframe(from, "8px"), easing: EASE }], CLOSE_MS);
  if (inner && typeof inner.animate === "function") {
    inner.animate([{ opacity: 1, filter: "blur(0px)" }, { opacity: 0, filter: "blur(6px)" }], {
      duration: 140,
      easing: "ease-in",
      fill: "none",
    });
  }
  try {
    await anim?.finished;
  } catch {
    /* 被下一次打开取消 */
  }
  if (token === generation && !open.value) present.value = false;
}

function syncToTrigger() {
  if (settling || !open.value) return;
  const from = triggerBox();
  if (!from) return;
  void grow(from, generation);
}

watch(open, (value) => {
  if (value) void playOpen();
  else if (present.value) void playClose();
});

function onKey(event: KeyboardEvent) {
  if (event.key === "Escape" && open.value) open.value = false;
}

function onPointerDown(event: PointerEvent) {
  if (!open.value) return;
  const target = event.target;
  if (!(target instanceof Node)) return;
  if (anchor.value?.contains(target) || shell.value?.contains(target)) return;
  open.value = false;
}

watch(content, (el) => {
  mutations.disconnect();
  if (el) mutations.observe(el, { childList: true, subtree: true });
});

watch(present, (value) => {
  if (value) {
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("resize", syncToTrigger);
  } else {
    document.removeEventListener("keydown", onKey);
    document.removeEventListener("pointerdown", onPointerDown, true);
    window.removeEventListener("resize", syncToTrigger);
  }
});

onBeforeUnmount(() => {
  generation += 1;
  mutations.disconnect();
  shellAnim?.cancel();
  document.removeEventListener("keydown", onKey);
  document.removeEventListener("pointerdown", onPointerDown, true);
  window.removeEventListener("resize", syncToTrigger);
});

function toggle() {
  open.value = !open.value;
}
</script>

<template>
  <div ref="anchor" class="morph-menu-anchor" @click="toggle">
    <slot name="trigger" :open="open" />
  </div>
  <Teleport to="body">
    <div
      v-if="present"
      ref="shell"
      class="morph-menu-shell"
      role="dialog"
      aria-modal="false"
      :data-open="open ? 'true' : 'false'"
    >
      <div ref="content" class="morph-menu-content">
        <slot />
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.morph-menu-anchor {
  display: inline-flex;
  flex: none;
}

.morph-menu-shell {
  position: fixed;
  z-index: 1040;
  visibility: hidden;
  overflow: hidden;
  box-sizing: border-box;
  background: var(--bg, #fff);
  color: var(--ink, #111);
  border-radius: 16px;
  box-shadow: var(--shadow-lg, 0 16px 40px rgb(0 0 0 / 16%));
}

.morph-menu-shell[data-ready="true"] {
  visibility: visible;
}

.morph-menu-content {
  height: auto;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
}

@media (prefers-reduced-motion: reduce) {
  .morph-menu-shell,
  .morph-menu-content {
    animation: none;
    transition: none;
  }
}
</style>
