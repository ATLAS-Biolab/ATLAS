<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { t } from "@/i18n";
import { imageGenPixelSize, isImageGenTrace } from "@/lib/toolTrace";
import type { DisplayMessage } from "@/types/message";

const props = defineProps<{
  message: DisplayMessage;
}>();

const canvasRef = ref<HTMLCanvasElement | null>(null);
const reduceMotion = ref(false);

let ditherFrame = 0;
let ditherStop: (() => void) | null = null;

const frameStyle = computed(() => {
  const box = imageGenPixelSize(props.message);
  if (!box) return { aspectRatio: "16 / 9" };
  return { aspectRatio: `${box.width} / ${box.height}` };
});

function startDither(canvas: HTMLCanvasElement) {
  const context = canvas.getContext("2d");
  if (!context) return () => undefined;
  const reduce = reduceMotion.value;
  const pointer = { x: 0, y: 0, targetX: 0, targetY: 0, inside: false };
  let width = 0;
  let height = 0;
  const gap = 10;

  const resize = () => {
    const rect = canvas.getBoundingClientRect();
    width = rect.width || canvas.clientWidth || 320;
    height = rect.height || canvas.clientHeight || 180;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    context.setTransform(dpr, 0, 0, dpr, 0, 0);
    pointer.x = width / 2;
    pointer.y = height / 2;
    pointer.targetX = pointer.x;
    pointer.targetY = pointer.y;
  };

  const draw = (time: number) => {
    context.clearRect(0, 0, width, height);
    if (!pointer.inside) {
      pointer.targetX = width / 2 + (reduce ? 0 : Math.sin(time / 1700) * width * 0.12);
      pointer.targetY = height / 2 + (reduce ? 0 : Math.cos(time / 2100) * height * 0.1);
    }
    const follow = reduce ? 1 : pointer.inside ? 0.16 : 0.045;
    pointer.x += (pointer.targetX - pointer.x) * follow;
    pointer.y += (pointer.targetY - pointer.y) * follow;
    const radius = Math.min(width, height) * 0.38;
    const columns = Math.ceil(width / gap) + 1;
    const rows = Math.ceil(height / gap) + 1;
    const offsetX = (width - (columns - 1) * gap) / 2;
    const offsetY = (height - (rows - 1) * gap) / 2;
    context.fillStyle = getComputedStyle(canvas).color;
    for (let row = 0; row < rows; row += 1) {
      for (let column = 0; column < columns; column += 1) {
        const anchorX = offsetX + column * gap;
        const anchorY = offsetY + row * gap;
        const deltaX = anchorX - pointer.x;
        const deltaY = anchorY - pointer.y;
        const distance = Math.hypot(deltaX, deltaY);
        const proximity = Math.max(0, 1 - distance / radius);
        const influence = proximity * proximity * (3 - 2 * proximity);
        const displacement = influence * influence * 9;
        const directionX = distance > 0 ? deltaX / distance : 0;
        const directionY = distance > 0 ? deltaY / distance : 0;
        context.globalAlpha = 0.17 + influence * 0.72;
        context.beginPath();
        context.arc(
          anchorX + directionX * displacement,
          anchorY + directionY * displacement,
          0.65 + influence * 0.85,
          0,
          Math.PI * 2,
        );
        context.fill();
      }
    }
    context.globalAlpha = 1;
  };

  const onMove = (event: PointerEvent) => {
    if (
      reduce ||
      typeof window.matchMedia !== "function" ||
      !window.matchMedia("(hover: hover) and (pointer: fine)").matches
    ) {
      return;
    }
    const rect = canvas.getBoundingClientRect();
    pointer.inside = true;
    pointer.targetX = event.clientX - rect.left;
    pointer.targetY = event.clientY - rect.top;
  };
  const onLeave = () => {
    pointer.inside = false;
  };

  resize();
  const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(resize);
  observer?.observe(canvas);
  canvas.addEventListener("pointermove", onMove);
  canvas.addEventListener("pointerleave", onLeave);
  const tick = (time: number) => {
    draw(time);
    if (!reduce) ditherFrame = window.requestAnimationFrame(tick);
  };
  tick(0);

  return () => {
    if (ditherFrame) window.cancelAnimationFrame(ditherFrame);
    ditherFrame = 0;
    observer?.disconnect();
    canvas.removeEventListener("pointermove", onMove);
    canvas.removeEventListener("pointerleave", onLeave);
  };
}

watch(
  [canvasRef, reduceMotion],
  () => {
    ditherStop?.();
    ditherStop = null;
    const canvas = canvasRef.value;
    if (!canvas) return;
    ditherStop = startDither(canvas);
  },
  { flush: "post" },
);

const motionQuery =
  typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;
const syncMotion = () => {
  reduceMotion.value = Boolean(motionQuery?.matches);
};
syncMotion();
motionQuery?.addEventListener("change", syncMotion);

onBeforeUnmount(() => {
  ditherStop?.();
  motionQuery?.removeEventListener("change", syncMotion);
});
</script>

<template>
  <section v-if="isImageGenTrace(message)" class="igen" aria-busy="true">
    <div class="igen__frame" :style="frameStyle">
      <canvas ref="canvasRef" class="igen__dither" aria-hidden="true" />
    </div>
    <div class="igen__status" role="status">
      <span class="igen__spin" aria-hidden="true"><i /><i /><i /><i /></span>
      <span>{{ t("chat.imageGen.generating") }}</span>
    </div>
  </section>
</template>

<style scoped>
.igen {
  width: 100%;
  max-width: 100%;
  color: var(--muted);
}

.igen__frame {
  position: relative;
  width: 100%;
  max-height: min(42vh, 280px);
  overflow: hidden;
  border-radius: 12px;
  background: color-mix(in srgb, var(--ink) 6%, transparent);
}

.igen__dither {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  color: var(--ink);
}

.igen__status {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  color: var(--muted);
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.5;
}

.igen__spin {
  display: grid;
  flex: none;
  width: 12px;
  height: 12px;
  grid-template-columns: 1fr 1fr;
  gap: 2px;
  animation: igen-spin 2.4s linear infinite;
}

.igen__spin i {
  display: block;
  width: 3px;
  height: 3px;
  border-radius: 1px;
  background: currentColor;
}

.igen__spin i:nth-child(2),
.igen__spin i:nth-child(3) {
  opacity: 0.55;
}

@keyframes igen-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .igen__spin {
    animation: none;
  }
}
</style>
