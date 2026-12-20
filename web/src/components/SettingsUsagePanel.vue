<template>
  <div class="usage-panel">
    <div v-if="loading && !quota" class="storage-card storage-card--skeleton" aria-busy="true">
      <span class="sk sk-label" />
      <div class="sk-row">
        <span class="sk sk-hero" />
        <span class="sk sk-pct" />
      </div>
      <span class="sk sk-bar" />
      <div class="sk-row">
        <span class="sk sk-foot-l" />
        <span class="sk sk-foot-r" />
      </div>
    </div>

    <div v-else-if="error && !quota" class="storage-card storage-card--error" role="alert">
      <span class="err">{{ error }}</span>
      <button type="button" class="atlas-btn atlas-btn-ghost retry-btn" @click="loadQuota">
        {{ t("portal.settings.usage.retry") }}
      </button>
    </div>

    <section
      v-else-if="quota"
      class="storage-card"
      :class="[`is-${state}`, hovered ? `hover-${hovered}` : '']"
      :data-state="state"
    >
      <div class="card-top">
        <h3 class="usage-title">{{ t("portal.settings.usage.storageTitle") }}</h3>
        <span v-if="quota.pending" class="pending-tag">
          <i class="pending-dot" aria-hidden="true" />
          {{ t("portal.settings.usage.pending") }}
        </span>
      </div>

      <div class="metric-row">
        <div class="metric-amount" :class="{ 'is-over': overQuota }">
          <span class="amount-num">{{ usedParts.value }}</span>
          <span v-if="usedParts.unit" class="amount-unit">{{ usedParts.unit }}</span>
          <span class="amount-sep" aria-hidden="true">/</span>
          <span class="amount-limit">{{ limitLabel }}</span>
        </div>
        <span v-if="percentLabel" class="metric-percent" :class="`is-${state}`">
          {{ percentLabel }}
        </span>
      </div>

      <div
        class="meter-track"
        role="progressbar"
        :aria-label="t('portal.settings.usage.storageTitle')"
        aria-valuemin="0"
        aria-valuemax="100"
        :aria-valuenow="ariaPercent"
        :aria-valuetext="meterLabel"
      >
        <div v-if="!isUnlimited" class="meter-ticks" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <div
          class="meter-fill"
          :class="{
            'is-unlimited': isUnlimited,
            'is-pending': quota.pending,
            'is-empty': !isUnlimited && !overQuota && quota.used_bytes <= 0,
          }"
          :style="barFillStyle"
          @mouseenter="hovered = 'used'"
          @mouseleave="hovered = null"
        />
        <div
          v-if="showFree"
          class="meter-free-hit"
          :style="{ left: `${barPercent.toFixed(2)}%` }"
          @mouseenter="hovered = 'free'"
          @mouseleave="hovered = null"
        />
      </div>

      <div class="usage-foot">
        <div class="usage-legend">
          <span
            class="legend-item"
            :class="{ 'is-active': hovered === 'used' }"
            @mouseenter="hovered = 'used'"
            @mouseleave="hovered = null"
          >
            <i class="swatch swatch--used" aria-hidden="true" />
            <span>{{ t("portal.settings.usage.used") }}</span>
          </span>
          <span
            v-if="showFree"
            class="legend-item"
            :class="{ 'is-active': hovered === 'free' }"
            @mouseenter="hovered = 'free'"
            @mouseleave="hovered = null"
          >
            <i class="swatch swatch--free" aria-hidden="true" />
            <span>{{ t("portal.settings.usage.free") }}</span>
            <span class="legend-num">{{ remainingFormatted }}</span>
          </span>
          <span v-else-if="overQuota && excessFormatted" class="legend-excess">
            {{ t("portal.settings.usage.excess", { amount: excessFormatted }) }}
          </span>
        </div>

        <span v-if="scannedAt" class="usage-scanned">{{ scannedAt }}</span>
      </div>
    </section>

    <SettingsTokenUsageCard />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import SettingsTokenUsageCard from "@/components/SettingsTokenUsageCard.vue";
import { authHeaders } from "@/composables/useAuth";
import { t } from "@/i18n";
import { formatDateTime } from "@/lib/formatTime";
import {
  fetchStorageQuota,
  formatQuotaPercent,
  formatStorageAmount,
  quotaExcessBytes,
  quotaIsOver,
  quotaMeterLabel,
  quotaRatio,
  quotaRemainingBytes,
  quotaState,
  splitStorageAmount,
  type StorageQuota,
} from "@/lib/storageQuota";

const quota = ref<StorageQuota | null>(null);
const loading = ref(true);
const error = ref("");
const ready = ref(false);
const hovered = ref<"used" | "free" | null>(null);

const state = computed(() => (quota.value ? quotaState(quota.value) : "normal"));
const isUnlimited = computed(() => quota.value?.quota_bytes === null);
const overQuota = computed(() => (quota.value ? quotaIsOver(quota.value) : false));
const ratio = computed(() => (quota.value ? quotaRatio(quota.value) : null));
const showFree = computed(() => Boolean(quota.value && !isUnlimited.value && !overQuota.value));

const usedParts = computed(() =>
  quota.value ? splitStorageAmount(quota.value.used_bytes) : { value: "0", unit: "B" },
);

const limitLabel = computed(() => {
  if (!quota.value) return "";
  return quota.value.quota_bytes === null
    ? t("files.quotaNoLimit")
    : formatStorageAmount(quota.value.quota_bytes);
});

const percentLabel = computed(() => (quota.value ? formatQuotaPercent(quota.value) : null));
const meterLabel = computed(() => (quota.value ? quotaMeterLabel(quota.value) : ""));

const remainingFormatted = computed(() => {
  if (!quota.value) return "";
  const bytes = quotaRemainingBytes(quota.value);
  return bytes === null ? "" : formatStorageAmount(bytes);
});

const excessFormatted = computed(() => {
  if (!quota.value) return "";
  const bytes = quotaExcessBytes(quota.value);
  return bytes > 0 ? formatStorageAmount(bytes) : "";
});

const scannedAt = computed(() =>
  quota.value?.scanned_at
    ? t("portal.settings.usage.scannedAt", { time: formatDateTime(quota.value.scanned_at) })
    : "",
);

const barPercent = computed(() => {
  const current = quota.value;
  if (!current) return 0;
  if (current.quota_bytes === null) return 100;
  return Math.min(100, Math.max(0, (ratio.value ?? 0) * 100));
});

const ariaPercent = computed(() => (isUnlimited.value ? 100 : Math.round((ratio.value ?? 0) * 100)));

const barFillStyle = computed(() => {
  const pct = ready.value ? barPercent.value : 0;
  const hasTinyFill = Boolean(quota.value && !isUnlimited.value && quota.value.used_bytes > 0);
  return {
    width: `${pct.toFixed(2)}%`,
    minWidth: ready.value && hasTinyFill ? "6px" : "0px",
  };
});

async function loadQuota() {
  loading.value = true;
  error.value = "";
  try {
    const result = await fetchStorageQuota(authHeaders("GET"));
    if (!result) {
      error.value = t("portal.settings.usage.loadFailed");
      return;
    }
    quota.value = result;
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(() => {
        ready.value = true;
      });
    } else {
      ready.value = true;
    }
  } catch {
    error.value = t("portal.settings.usage.loadFailed");
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void loadQuota();
});
</script>

<style scoped>
.usage-panel {
  display: grid;
  gap: 14px;
  margin-top: 14px;
}

.storage-card {
  --tone: var(--atlas-accent);
  --tone-start: color-mix(in srgb, var(--atlas-accent) 88%, #1d4ed8);
  --tone-end: color-mix(in srgb, var(--atlas-accent) 78%, #818cf8);
  --track-bg: color-mix(in srgb, var(--atlas-fg) 8%, var(--atlas-surface));

  display: grid;
  gap: 14px;
  padding: 20px 22px 18px;
  border-radius: 14px;
  border: 1px solid color-mix(in srgb, var(--atlas-fg) 8%, transparent);
  background: color-mix(in srgb, var(--atlas-fg) 3%, var(--atlas-surface));
  box-shadow:
    inset 0 1px 0 color-mix(in srgb, #ffffff 6%, transparent),
    0 1px 2px rgba(0, 0, 0, 0.04);
  font-variant-numeric: tabular-nums;
}

.storage-card.is-warning {
  --tone: var(--atlas-warning);
  --tone-start: color-mix(in srgb, var(--atlas-warning) 90%, #d97706);
  --tone-end: var(--atlas-warning);
}

.storage-card.is-over {
  --tone: var(--atlas-danger);
  --tone-start: color-mix(in srgb, var(--atlas-danger) 86%, #b91c1c);
  --tone-end: var(--atlas-danger);
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.usage-title {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
  line-height: 1.3;
}

.pending-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--atlas-accent);
}

.pending-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
  animation: usage-pulse 1.5s ease-in-out infinite;
}

.metric-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-top: -4px;
}

.metric-amount {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px;
  line-height: 1.1;
  color: var(--atlas-fg);
}

.metric-amount.is-over .amount-num,
.metric-amount.is-over .amount-unit {
  color: var(--atlas-danger);
}

.amount-num {
  font-size: 28px;
  font-weight: 650;
  letter-spacing: -0.03em;
}

.amount-unit {
  font-size: 14px;
  font-weight: 600;
}

.amount-sep {
  margin: 0 3px 0 4px;
  font-size: 14px;
  color: var(--atlas-fg-subtle);
}

.amount-limit {
  font-size: 14px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
}

.metric-percent {
  flex: none;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--atlas-fg-muted);
}

.metric-percent.is-warning {
  color: var(--atlas-warning);
}

.metric-percent.is-over {
  color: var(--atlas-danger);
}

.meter-track {
  position: relative;
  height: 10px;
  border-radius: 999px;
  background: var(--track-bg);
  border: 1px solid color-mix(in srgb, var(--atlas-fg) 6%, transparent);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.14);
  overflow: hidden;
  transition: background 0.16s ease, border-color 0.16s ease;
}

.storage-card.hover-free .meter-track {
  background: color-mix(in srgb, var(--atlas-fg) 13%, var(--atlas-surface));
  border-color: color-mix(in srgb, var(--atlas-fg) 13%, transparent);
}

.meter-ticks {
  pointer-events: none;
  position: absolute;
  inset: 0;
  display: flex;
  justify-content: space-evenly;
}

.meter-ticks span {
  width: 1px;
  height: 100%;
  background: color-mix(in srgb, var(--atlas-fg) 7%, transparent);
}

.meter-fill {
  position: relative;
  z-index: 1;
  height: 100%;
  max-width: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--tone-start) 0%, var(--tone-end) 100%);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.24),
    0 0 10px color-mix(in srgb, var(--tone) 24%, transparent);
  overflow: hidden;
  transition:
    width 0.6s cubic-bezier(0.16, 1, 0.3, 1),
    filter 0.16s ease,
    opacity 0.16s ease;
}

.meter-fill.is-empty {
  box-shadow: none;
}

.meter-fill.is-unlimited {
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--tone-start) 72%, transparent) 0%,
    var(--tone-end) 55%,
    color-mix(in srgb, var(--tone-start) 68%, transparent) 100%
  );
}

.meter-fill.is-pending::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    110deg,
    transparent 20%,
    rgba(255, 255, 255, 0.28) 50%,
    transparent 80%
  );
  transform: translateX(-100%);
  animation: usage-shimmer 1.6s ease-in-out infinite;
}

.storage-card.hover-used .meter-fill {
  filter: brightness(1.08);
}

.storage-card.hover-free .meter-fill {
  opacity: 0.72;
}

.meter-free-hit {
  position: absolute;
  z-index: 2;
  top: 0;
  right: 0;
  bottom: 0;
}

.usage-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  font-size: 12px;
  color: var(--atlas-fg-muted);
}

.usage-legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: default;
  transition: color 0.15s ease;
}

.legend-item.is-active {
  color: var(--atlas-fg);
}

.swatch {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  flex: none;
}

.swatch--used {
  background: var(--tone);
}

.swatch--free {
  background: color-mix(in srgb, var(--atlas-fg) 22%, var(--atlas-surface));
}

.legend-num {
  color: var(--atlas-fg);
  font-weight: 500;
}

.legend-excess {
  color: var(--atlas-danger);
  font-weight: 500;
}

.usage-scanned {
  margin-left: auto;
  color: var(--atlas-fg-subtle);
}

.storage-card--error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
}

.err {
  font-size: 13px;
  color: var(--atlas-danger);
}

.retry-btn {
  flex: none;
}

.sk-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.sk {
  position: relative;
  overflow: hidden;
  display: block;
  border-radius: 999px;
  background: color-mix(in srgb, var(--atlas-fg) 8%, transparent);
}

.sk::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    transparent 0%,
    color-mix(in srgb, var(--atlas-fg) 8%, transparent) 50%,
    transparent 100%
  );
  transform: translateX(-100%);
  animation: usage-shimmer 1.5s ease-in-out infinite;
}

.sk-label { width: 64px; height: 12px; }
.sk-hero { width: 176px; height: 26px; }
.sk-pct { width: 42px; height: 14px; }
.sk-bar { width: 100%; height: 10px; }
.sk-foot-l { width: 136px; height: 12px; }
.sk-foot-r { width: 152px; height: 12px; }

@keyframes usage-shimmer {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(100%); }
}

@keyframes usage-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.4; }
}

@media (max-width: 520px) {
  .storage-card {
    padding: 16px 16px 15px;
  }

  .amount-num {
    font-size: 24px;
  }

  .usage-scanned {
    margin-left: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .meter-fill { transition: none; }
  .meter-fill.is-pending::after,
  .pending-dot,
  .sk::after { animation: none; }
}
</style>
