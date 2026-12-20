<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="logout-backdrop"
      role="dialog"
      aria-modal="true"
      :aria-label="t('portal.account.logoutConfirmTitle')"
      @mousedown.self="emit('close')"
      @keydown.escape="emit('close')"
    >
      <section class="logout-card">
        <h3 class="logout-title">{{ t("portal.account.logoutConfirmTitle") }}</h3>

        <div class="logout-user">
          <div class="logout-avatar" aria-hidden="true">
            <img v-if="avatarUrl" :src="avatarUrl" alt="" class="logout-avatar-img" />
            <span v-else>{{ initials }}</span>
          </div>
          <div class="logout-user-meta">
            <div class="logout-user-name">{{ displayName }}</div>
          </div>
        </div>

        <div class="logout-actions">
          <button
            type="button"
            class="logout-btn logout-btn-primary"
            :disabled="busy"
            @click="emit('confirm')"
          >
            {{ t("portal.account.logoutConfirmAction") }}
          </button>
          <button
            type="button"
            class="logout-btn logout-btn-secondary"
            :disabled="busy"
            @click="emit('close')"
          >
            {{ t("common.cancel") }}
          </button>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

defineProps<{
  open: boolean;
  busy?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  confirm: [];
}>();

const auth = useAuthStore();

const displayName = computed(() => auth.displayName);
const avatarUrl = computed(() => auth.avatarUrl || null);
const initials = computed(() => {
  const source = displayName.value.trim();
  if (!source) return "U";
  const parts = source.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return `${parts[0]![0] ?? ""}${parts[1]![0] ?? ""}`.toUpperCase() || "U";
  }
  return source.slice(0, 2).toUpperCase();
});
</script>

<style scoped>
.logout-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1400;
  display: grid;
  place-items: center;
  padding: 1.25rem;
  background: rgba(15, 18, 24, 0.42);
  backdrop-filter: blur(3px);
}

.logout-card {
  width: min(100%, 360px);
  padding: 28px 24px 22px;
  border-radius: 22px;
  background: var(--bg, #fff);
  color: var(--ink, #1a1a1a);
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.18);
  display: grid;
  gap: 20px;
}

.logout-title {
  margin: 0;
  text-align: center;
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.35;
}

.logout-user {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--line, #e6e8ec);
  border-radius: 16px;
  background: var(--bg, #fff);
  min-width: 0;
}

.logout-avatar {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  flex: none;
  display: grid;
  place-items: center;
  background: var(--ink, #1a1a1a);
  color: var(--bg, #fff);
  font-size: 14px;
  font-weight: 700;
  overflow: hidden;
}

[data-theme="dark"] .logout-avatar {
  background: var(--surface-3);
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--line-2);
}

.logout-avatar-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.logout-user-meta {
  min-width: 0;
  flex: 1;
}

.logout-user-name {
  font-size: 15px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logout-actions {
  display: grid;
  gap: 10px;
}

.logout-btn {
  appearance: none;
  width: 100%;
  height: 46px;
  border-radius: 999px;
  font: inherit;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease, opacity 0.15s ease;
}

.logout-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.logout-btn-primary {
  border: 1px solid var(--ink, #1a1a1a);
  background: var(--ink, #1a1a1a);
  color: var(--bg, #fff);
}

.logout-btn-primary:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink, #1a1a1a) 88%, #fff);
}

.logout-btn-secondary {
  border: 1px solid var(--line-2, #d8dbe2);
  background: var(--bg, #fff);
  color: var(--ink, #1a1a1a);
}

.logout-btn-secondary:hover:not(:disabled) {
  background: var(--surface-2, #f0f1f3);
}
</style>
