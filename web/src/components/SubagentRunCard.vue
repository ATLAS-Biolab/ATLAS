<script setup lang="ts">
import { normalizeCanonicalSubagentStatus } from "@/lib/subagentDelegation";

withDefaults(
  defineProps<{
    title: string;
    status: string;
    statusLabel: string;
    /** Live progress / short preview under the title. */
    preview?: string;
    /** fold = compact name row in「已处理」; live = running card with meta. */
    variant?: "live" | "fold";
  }>(),
  {
    preview: "",
    variant: "live",
  },
);

const emit = defineEmits<{
  click: [];
}>();

function normalizeStatus(status: string): string {
  return normalizeCanonicalSubagentStatus(status);
}
</script>

<template>
  <button
    v-if="variant === 'fold'"
    type="button"
    class="subagent-card subagent-card--fold"
    :class="{ 'subagent-card--fold-meta': Boolean(preview) }"
    :data-state="normalizeStatus(status)"
    @click="emit('click')"
  >
    <div class="subagent-card-fold-main">
      <span class="subagent-card-title">{{ title }}</span>
      <span class="subagent-card-state" :data-state="normalizeStatus(status)">{{
        statusLabel
      }}</span>
    </div>
    <p v-if="preview" class="subagent-card-meta subagent-card-meta--fold">{{ preview }}</p>
  </button>

  <button
    v-else
    type="button"
    class="subagent-card subagent-card--live"
    :data-state="normalizeStatus(status)"
    @click="emit('click')"
  >
    <div class="subagent-card-head">
      <span class="subagent-card-title">{{ title }}</span>
      <span
        v-if="normalizeStatus(status) === 'running'"
        class="subagent-sq-loader"
        aria-hidden="true"
      >
        <i /><i /><i /><i />
      </span>
      <span class="subagent-card-state" :data-state="normalizeStatus(status)">{{
        statusLabel
      }}</span>
    </div>
    <p v-if="preview" class="subagent-card-meta">
      <span
        v-if="normalizeStatus(status) === 'running'"
        class="subagent-meta-dot"
        aria-hidden="true"
      />
      {{ preview }}
    </p>
  </button>
</template>

<style scoped>
.subagent-card {
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  margin: 0;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: var(--r);
  background: color-mix(in srgb, var(--muted) 2.5%, var(--bg));
  text-align: left;
  cursor: pointer;
  user-select: none;
  box-sizing: border-box;
  font: inherit;
  color: inherit;
}
.subagent-card--live:hover {
  border-color: var(--line-2);
  background: color-mix(in srgb, var(--muted) 5%, var(--bg));
}
.subagent-card[data-state="running"] {
  border-color: color-mix(in srgb, var(--blue) 28%, var(--line));
}
.subagent-card--fold {
  flex-direction: row;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.subagent-card--fold-meta {
  flex-direction: column;
  align-items: stretch;
  gap: 3px;
}
.subagent-card-fold-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.subagent-card-meta--fold {
  padding-left: 0;
}
.subagent-card--fold:hover {
  border-color: var(--line-2);
  background: color-mix(in srgb, var(--muted) 5%, var(--bg));
}
.subagent-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.subagent-card-title {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  font-weight: 650;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subagent-card--fold .subagent-card-title {
  font-size: 12.5px;
  font-weight: 600;
}
.subagent-card-state {
  flex: none;
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
}
.subagent-card-state[data-state="running"] {
  color: var(--blue);
}
.subagent-card-state[data-state="failed"] {
  color: var(--danger, #c44);
}
.subagent-card-state[data-state="cancelled"] {
  color: var(--muted);
}
.subagent-card-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  max-width: 100%;
  font-size: 12px;
  line-height: 1.4;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subagent-meta-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--blue);
  opacity: 0.85;
  animation: subagent-meta-blink 1s ease-in-out infinite;
}

@keyframes subagent-meta-blink {
  0%,
  100% {
    opacity: 0.35;
  }
  50% {
    opacity: 1;
  }
}

.subagent-sq-loader {
  flex: none;
  display: grid;
  grid-template-columns: 5px 5px;
  grid-template-rows: 5px 5px;
  gap: 2px;
}
.subagent-sq-loader i {
  display: block;
  width: 5px;
  height: 5px;
  border-radius: 0.5px;
  background: color-mix(in srgb, var(--blue) 22%, var(--bg));
  animation: subagent-sq-pulse 1.05s steps(1, end) infinite;
}
.subagent-sq-loader i:nth-child(1) {
  animation-delay: 0s;
}
.subagent-sq-loader i:nth-child(2) {
  animation-delay: 0.2625s;
}
.subagent-sq-loader i:nth-child(3) {
  animation-delay: 0.7875s;
}
.subagent-sq-loader i:nth-child(4) {
  animation-delay: 0.525s;
}

@keyframes subagent-sq-pulse {
  0%,
  24.9% {
    background: color-mix(in srgb, var(--blue) 78%, var(--ink));
  }
  25%,
  100% {
    background: color-mix(in srgb, var(--blue) 18%, var(--bg));
  }
}
</style>
