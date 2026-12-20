<template>
  <div
    v-if="open"
    class="dialog-backdrop"
    role="dialog"
    aria-modal="true"
    :style="{ zIndex }"
    @mousedown.self="dismissible && $emit('close')"
  >
    <section class="dialog atlas-card" :class="[`dialog-${size}`, { 'dialog-fill': fill }]">
      <header class="dialog-header">
        <div class="title-block">
          <div class="title-row">
            <h3 :title="title">{{ title }}</h3>
            <span v-if="status" class="dialog-status" :data-tone="statusTone">{{ status }}</span>
          </div>
          <p v-if="description">{{ description }}</p>
        </div>
        <div class="header-actions">
          <slot name="header-extra" />
          <button v-if="dismissible" type="button" class="close-btn" :aria-label="t('common.close')" @click="$emit('close')">×</button>
        </div>
      </header>
      <div class="dialog-body">
        <slot />
      </div>
      <footer v-if="$slots.footer">
        <slot name="footer" />
      </footer>
    </section>
  </div>
</template>

<script setup lang="ts">
import { t } from "@/i18n";
withDefaults(defineProps<{
  open: boolean;
  dismissible?: boolean;
  title: string;
  description?: string;
  /** Optional status pill on the same row as the title (right-aligned in the title block). */
  status?: string;
  statusTone?: "default" | "accent" | "danger";
  size?: "sm" | "md" | "lg" | "xl";
  /** Keep the shell at max-height even when the slot is short. */
  fill?: boolean;
  /** Stacking order; invite dialogs sit above the notification overlay (1100). */
  zIndex?: number;
}>(), {
  size: "md",
  dismissible: true,
  statusTone: "default",
  fill: false,
  zIndex: 100,
});

defineEmits<{
  close: [];
}>();
</script>

<style scoped>
.dialog-backdrop {
  position: fixed;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 1rem;
  background: var(--atlas-overlay);
  backdrop-filter: blur(4px);
  overscroll-behavior: contain;
}

.dialog {
  width: min(100%, 28rem);
  max-width: 100%;
  max-height: min(86vh, 56rem);
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 1.1rem;
  box-shadow: var(--atlas-shadow-lg);
  overflow: hidden;
}

.dialog-sm {
  width: min(100%, 24rem);
}

.dialog-lg {
  width: min(100%, 64rem);
}

.dialog-xl {
  width: min(100%, 80rem);
}

.dialog-fill {
  height: min(86vh, 56rem);
}

.dialog-fill .dialog-body {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
  margin-bottom: 1rem;
}

.title-block {
  min-width: 0;
  flex: 1;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

h3,
p {
  margin: 0;
}

h3 {
  flex: 1;
  min-width: 0;
  font-size: 1.05rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dialog-status {
  flex: none;
  font-size: 0.8rem;
  font-weight: 650;
  color: var(--atlas-fg-muted);
}
.dialog-status[data-tone="accent"] {
  color: var(--blue, #3b82f6);
}
.dialog-status[data-tone="danger"] {
  color: var(--danger, #c44);
}

p {
  margin-top: 0.25rem;
  color: var(--atlas-fg-muted);
  font-size: 0.88rem;
  line-height: 1.45;
}

.close-btn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--atlas-fg-muted);
  cursor: pointer;
  font-size: 18px;
  line-height: 1;
}

.dialog-body {
  display: grid;
  gap: 0.8rem;
  min-width: 0;
  min-height: 0;
  max-width: 100%;
  overflow-x: hidden;
  overflow-y: auto;
}

footer {
  display: flex;
  justify-content: flex-end;
  gap: 0.55rem;
  margin-top: 1rem;
}
</style>
