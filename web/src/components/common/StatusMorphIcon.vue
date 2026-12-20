<script setup lang="ts">
withDefaults(
  defineProps<{
    state: "idle" | "loading" | "success" | "error";
    size?: number;
  }>(),
  { size: 15 },
);
</script>

<template>
  <span
    class="morph-icon"
    :class="`is-${state}`"
    :style="{ width: `${size}px`, height: `${size}px` }"
    aria-hidden="true"
  >
    <svg viewBox="0 0 16 16" fill="none" :width="size" :height="size">
      <circle
        class="morph-track"
        cx="8"
        cy="8"
        r="6"
        stroke="currentColor"
        stroke-width="1.5"
      />
      <circle
        class="morph-arc"
        cx="8"
        cy="8"
        r="6"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linecap="round"
      />
      <path
        class="morph-check"
        d="M4.6 8.3 6.9 10.6 11.5 5.6"
        stroke="currentColor"
        stroke-width="1.7"
        stroke-linecap="round"
        stroke-linejoin="round"
      />
      <path
        class="morph-cross"
        d="M5.4 5.4 10.6 10.6M10.6 5.4 5.4 10.6"
        stroke="currentColor"
        stroke-width="1.7"
        stroke-linecap="round"
      />
    </svg>
  </span>
</template>

<style scoped>
.morph-icon {
  display: inline-grid;
  place-items: center;
  flex: none;
}

.morph-track {
  opacity: 0;
  transition: opacity 180ms ease;
}

.morph-arc {
  stroke-dasharray: 28 38;
  stroke-dashoffset: 0;
  transform-origin: center;
  opacity: 0;
  transition: opacity 180ms ease;
}

.morph-check {
  stroke-dasharray: 14;
  stroke-dashoffset: 14;
  opacity: 0;
  transition:
    stroke-dashoffset 260ms cubic-bezier(0.22, 1, 0.36, 1) 40ms,
    opacity 140ms ease;
}

.morph-cross {
  stroke-dasharray: 16;
  stroke-dashoffset: 16;
  opacity: 0;
  transition:
    stroke-dashoffset 220ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 140ms ease;
}

.is-loading .morph-track {
  opacity: 0.2;
}

.is-loading .morph-arc {
  opacity: 1;
  animation: morph-spin 720ms linear infinite;
}

.is-success {
  color: var(--ok);
  animation: morph-pop 280ms cubic-bezier(0.22, 1, 0.36, 1);
}

.is-success .morph-check {
  opacity: 1;
  stroke-dashoffset: 0;
}

.is-error {
  color: var(--err);
  animation: morph-pop 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

.is-error .morph-cross {
  opacity: 1;
  stroke-dashoffset: 0;
}

@keyframes morph-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes morph-pop {
  0% {
    transform: scale(0.84);
  }
  60% {
    transform: scale(1.08);
  }
  100% {
    transform: scale(1);
  }
}
</style>
