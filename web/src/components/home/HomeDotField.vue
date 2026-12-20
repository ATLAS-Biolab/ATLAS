<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";

const props = defineProps<{ dark?: boolean }>();

const SPACING = 24;
const REACH = 190;
const EASE = 0.12;

const canvasRef = ref<HTMLCanvasElement | null>(null);
let ctx: CanvasRenderingContext2D | null = null;
let width = 0;
let height = 0;
let frame = 0;
let visible = true;
let start = 0;
let observer: IntersectionObserver | null = null;
let resizeObserver: ResizeObserver | null = null;
const pointer = { x: -1e4, y: -1e4, tx: -1e4, ty: -1e4 };

function reducedMotion(): boolean {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function draw(now: number) {
  if (!ctx) return;
  pointer.x += (pointer.tx - pointer.x) * EASE;
  pointer.y += (pointer.ty - pointer.y) * EASE;
  const time = reducedMotion() ? 0 : (now - start) / 1000;
  const ink = props.dark ? "244,246,249" : "17,19,24";
  const cx = width / 2;
  const cy = height * 0.36;
  ctx.clearRect(0, 0, width, height);
  for (let y = SPACING / 2; y < height; y += SPACING) {
    for (let x = SPACING / 2; x < width; x += SPACING) {
      const dx = x - pointer.x;
      const dy = y - pointer.y;
      const dist = Math.hypot(dx, dy) || 1;
      const near = Math.max(0, 1 - dist / REACH);
      // 自中心向外扩散的细环，给静态网格一点呼吸感
      const ring = Math.max(0, Math.sin(Math.hypot(x - cx, y - cy) / 56 - time * 1.4)) ** 8;
      const push = near * near * 10;
      const px = x + (dx / dist) * push;
      const py = y + (dy / dist) * push;
      const alpha = 0.13 + ring * 0.22 + near * 0.62;
      const radius = 0.85 + ring * 0.45 + near * 1.5;
      ctx.fillStyle = near > 0.04 ? `rgba(47,91,234,${alpha})` : `rgba(${ink},${alpha})`;
      ctx.beginPath();
      ctx.arc(px, py, radius, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

function loop(now: number) {
  draw(now);
  frame = visible && !document.hidden && !reducedMotion() ? requestAnimationFrame(loop) : 0;
}

function play() {
  if (!frame && ctx) frame = requestAnimationFrame(loop);
}

function resize() {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const box = canvas.getBoundingClientRect();
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  width = box.width;
  height = box.height;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  ctx = canvas.getContext("2d");
  ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw(performance.now());
}

function onPointer(event: PointerEvent) {
  const box = canvasRef.value?.getBoundingClientRect();
  if (!box) return;
  pointer.tx = event.clientX - box.left;
  pointer.ty = event.clientY - box.top;
  play();
}

function onLeave() {
  pointer.tx = -1e4;
  pointer.ty = -1e4;
}

function onVisibility() {
  if (!document.hidden) play();
}

onMounted(() => {
  start = performance.now();
  resize();
  window.addEventListener("pointermove", onPointer, { passive: true });
  document.documentElement.addEventListener("pointerleave", onLeave);
  document.addEventListener("visibilitychange", onVisibility);
  if (typeof ResizeObserver !== "undefined" && canvasRef.value) {
    resizeObserver = new ResizeObserver(resize);
    resizeObserver.observe(canvasRef.value);
  }
  if (typeof IntersectionObserver !== "undefined" && canvasRef.value) {
    observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) play();
    });
    observer.observe(canvasRef.value);
  }
  play();
});

onUnmounted(() => {
  cancelAnimationFrame(frame);
  window.removeEventListener("pointermove", onPointer);
  document.documentElement.removeEventListener("pointerleave", onLeave);
  document.removeEventListener("visibilitychange", onVisibility);
  observer?.disconnect();
  resizeObserver?.disconnect();
});
</script>

<template>
  <canvas ref="canvasRef" class="dot-field" aria-hidden="true" />
</template>
