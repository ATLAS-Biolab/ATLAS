<template>
  <section
    class="token-card"
    :class="{
      'is-refreshing': loading && Boolean(usage),
      'hover-prompt': hoveredSegment === 'prompt',
      'hover-completion': hoveredSegment === 'completion',
    }"
    :aria-busy="loading"
  >
    <div class="card-top">
      <h3 class="usage-title">{{ t("portal.settings.usage.tokenTitle") }}</h3>
      <AtlasPillSwitch
        class="range-switch"
        :count="presets.length"
        :index="presetIndex"
        :label="t('portal.settings.usage.rangeAria')"
      >
        <button
          v-for="item in presets"
          :key="item.id"
          type="button"
          role="tab"
          :aria-selected="preset === item.id"
          :class="{ active: preset === item.id }"
          @click="selectPreset(item.id)"
        >
          {{ t(item.labelKey) }}
        </button>
      </AtlasPillSwitch>
    </div>

    <div v-if="loading && !usage" class="token-skeleton">
      <div class="sk-row">
        <span class="sk sk-hero" />
        <span class="sk sk-calls" />
      </div>
      <span class="sk sk-bar" />
      <div class="sk-row">
        <span class="sk sk-foot-l" />
        <span class="sk sk-foot-r" />
      </div>
      <div class="sk-bars">
        <span v-for="n in 7" :key="n" class="sk sk-col" />
      </div>
    </div>

    <div v-else-if="error && !usage" class="token-error" role="alert">
      <span class="err">{{ error }}</span>
      <button type="button" class="atlas-btn atlas-btn-ghost retry-btn" @click="loadUsage">
        {{ t("portal.settings.usage.retry") }}
      </button>
    </div>

    <template v-else-if="usage">
      <div class="metric-row">
        <div
          class="metric-amount"
          :title="`${formatCount(usage.total_tokens)} ${t('portal.settings.usage.tokenUnit')}`"
        >
          <span class="amount-num">{{ totalParts.value }}</span>
          <span v-if="totalParts.unit" class="amount-unit">{{ totalParts.unit }}</span>
          <span class="amount-label">{{ t("portal.settings.usage.tokenUnit") }}</span>
        </div>
        <span class="metric-calls">
          {{ t("portal.settings.usage.callsCount", { n: usage.calls }) }}
        </span>
      </div>

      <p v-if="provenanceNote" class="token-provenance" data-testid="personal-usage-provenance">
        {{ provenanceNote }}
      </p>

      <p v-if="isEmpty" class="token-empty">
        {{ t("portal.settings.usage.tokenEmpty") }}
      </p>

      <template v-else>
        <div
          v-if="ioSum > 0"
          class="io-track"
          role="img"
          :aria-label="t('portal.settings.usage.tokenBarAria')"
        >
          <div
            v-if="promptPercent > 0"
            class="io-segment io-segment--prompt"
            :style="{ width: `${ready ? promptPercent : 0}%` }"
            @mouseenter="hoveredSegment = 'prompt'"
            @mouseleave="hoveredSegment = null"
          />
          <div
            v-if="completionPercent > 0"
            class="io-segment io-segment--completion"
            :style="{ width: `${ready ? completionPercent : 0}%` }"
            @mouseenter="hoveredSegment = 'completion'"
            @mouseleave="hoveredSegment = null"
          />
        </div>

        <div class="io-legend">
          <div class="io-legend-main">
            <span
              class="legend-item"
              :class="{ 'is-active': hoveredSegment === 'prompt' }"
              :title="formatCount(usage.prompt_tokens)"
              @mouseenter="hoveredSegment = 'prompt'"
              @mouseleave="hoveredSegment = null"
            >
              <i class="swatch swatch--prompt" aria-hidden="true" />
              <span>{{ t("portal.settings.usage.promptTokens") }}</span>
              <span class="legend-num">{{ formatTokenCompact(usage.prompt_tokens) }}</span>
            </span>
            <span
              class="legend-item"
              :class="{ 'is-active': hoveredSegment === 'completion' }"
              :title="formatCount(usage.completion_tokens)"
              @mouseenter="hoveredSegment = 'completion'"
              @mouseleave="hoveredSegment = null"
            >
              <i class="swatch swatch--completion" aria-hidden="true" />
              <span>{{ t("portal.settings.usage.completionTokens") }}</span>
              <span class="legend-num">{{ formatTokenCompact(usage.completion_tokens) }}</span>
            </span>
          </div>
          <span class="legend-cached" :title="formatCount(usage.cached_tokens)">
            <span>{{ t("portal.settings.usage.cachedTokens") }}</span>
            <span class="legend-num">{{ formatTokenCompact(usage.cached_tokens) }}</span>
            <span v-if="cacheHitRateText" class="cache-rate">{{ cacheHitRateText }}</span>
          </span>
        </div>

        <div v-if="showTrend" class="sub-section trend-section">
          <div class="sub-head">
            <span class="sub-title">{{ t("portal.settings.usage.dailyTrend") }}</span>
            <span class="trend-readout" :class="{ 'is-focused': Boolean(activeDay) }">
              <template v-if="activeDay">
                <strong>{{ activeDay.label }}</strong>
                <span>{{ formatTokenCompact(activeDay.total_tokens) }}</span>
                <span class="readout-sep" aria-hidden="true">·</span>
                <span>{{ t("portal.settings.usage.promptTokens") }} {{ formatTokenCompact(activeDay.prompt_tokens) }}</span>
                <span class="readout-sep" aria-hidden="true">/</span>
                <span>{{ t("portal.settings.usage.completionTokens") }} {{ formatTokenCompact(activeDay.completion_tokens) }}</span>
                <span class="readout-sep" aria-hidden="true">·</span>
                <span>{{ t("portal.settings.usage.callsShort", { n: activeDay.calls }) }}</span>
              </template>
              <template v-else-if="dateSpanLabel">
                {{ dateSpanLabel }}
              </template>
            </span>
          </div>

          <div
            class="trend-plot"
            :class="{ 'is-dense': usage.days.length > 14, 'has-active': activeDayIndex !== null }"
            @mouseleave="activeDayIndex = null"
          >
            <div class="trend-gridline" aria-hidden="true" />
            <div class="trend-bars">
              <button
                v-for="(day, idx) in usage.days"
                :key="day.dateKey"
                type="button"
                class="trend-col"
                :class="{ 'is-active': activeDayIndex === idx, 'is-zero': day.total_tokens <= 0 }"
                :aria-label="dayAriaLabel(day)"
                :title="dayAriaLabel(day)"
                @mouseenter="activeDayIndex = idx"
                @focus="activeDayIndex = idx"
                @blur="activeDayIndex = null"
              >
                <span class="trend-stack" :style="{ height: dayBarHeight(day) }">
                  <span
                    v-if="day.completion_tokens > 0"
                    class="trend-part trend-part--completion"
                    :style="{ flexGrow: day.completion_tokens }"
                  />
                  <span
                    v-if="day.prompt_tokens > 0"
                    class="trend-part trend-part--prompt"
                    :style="{ flexGrow: day.prompt_tokens }"
                  />
                  <span
                    v-if="day.total_tokens > 0 && day.prompt_tokens <= 0 && day.completion_tokens <= 0"
                    class="trend-part trend-part--prompt"
                    :style="{ flexGrow: 1 }"
                  />
                </span>
              </button>
            </div>
          </div>

          <div v-if="usage.days.length <= 14" class="trend-axis trend-axis--cols">
            <span
              v-for="(day, idx) in usage.days"
              :key="day.dateKey"
              :class="{ 'is-active': activeDayIndex === idx }"
            >
              {{ day.label }}
            </span>
          </div>
          <div v-else class="trend-axis trend-axis--sparse">
            <span v-for="label in sparseAxisLabels" :key="label">{{ label }}</span>
          </div>
        </div>

        <div v-if="usage.models.length" class="sub-section model-section">
          <div class="sub-head">
            <span class="sub-title">{{ t("portal.settings.usage.byModel") }}</span>
            <span class="sub-meta">
              {{ t("portal.settings.usage.modelCount", { n: usage.models.length }) }}
            </span>
          </div>

          <ul class="model-list">
            <li v-for="row in visibleModels" :key="row.model || '__unknown__'" class="model-item">
              <div class="model-top">
                <span class="model-name" :title="modelDisplayName(row.model)">
                  {{ modelDisplayName(row.model) }}
                </span>
                <div class="model-nums">
                  <span class="model-total" :title="formatCount(row.total_tokens)">
                    {{ formatTokenCompact(row.total_tokens) }}
                  </span>
                  <span class="model-share">{{ formatSharePercent(row.share) }}</span>
                </div>
              </div>
              <div class="model-bar-track" aria-hidden="true">
                <div
                  class="model-bar-fill"
                  :style="{ width: modelBarWidth(row) }"
                />
              </div>
              <div class="model-meta">
                <span>
                  {{ t("portal.settings.usage.promptTokens") }} {{ formatTokenCompact(row.prompt_tokens) }}
                </span>
                <span class="meta-dot" aria-hidden="true">·</span>
                <span>
                  {{ t("portal.settings.usage.completionTokens") }} {{ formatTokenCompact(row.completion_tokens) }}
                </span>
                <template v-if="row.cached_tokens > 0">
                  <span class="meta-dot" aria-hidden="true">·</span>
                  <span>
                    {{ t("portal.settings.usage.cachedTokens") }} {{ formatTokenCompact(row.cached_tokens) }}
                  </span>
                </template>
                <span class="meta-dot" aria-hidden="true">·</span>
                <span>{{ t("portal.settings.usage.callsShort", { n: row.calls }) }}</span>
              </div>
            </li>
          </ul>

          <button
            v-if="hasHiddenModels"
            type="button"
            class="models-toggle"
            @click="modelsExpanded = !modelsExpanded"
          >
            {{
              modelsExpanded
                ? t("portal.settings.usage.collapseModels")
                : t("portal.settings.usage.showAllModels", { n: usage.models.length })
            }}
          </button>
        </div>
      </template>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import { authHeaders } from "@/composables/useAuth";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";
import {
  fetchPersonalTokenUsage,
  formatSharePercent,
  formatTokenCompact,
  splitTokenAmount,
  type PersonalTokenUsage,
  type TokenUsageDayPoint,
  type TokenUsageModelRow,
  type TokenUsagePreset,
} from "@/lib/tokenUsage";

const DEFAULT_VISIBLE_MODELS = 5;

const presets: ReadonlyArray<{ id: TokenUsagePreset; labelKey: string }> = [
  { id: "today", labelKey: "portal.settings.usage.presetToday" },
  { id: "7d", labelKey: "portal.settings.usage.preset7d" },
  { id: "30d", labelKey: "portal.settings.usage.preset30d" },
  { id: "all", labelKey: "portal.settings.usage.presetAll" },
];

const preset = ref<TokenUsagePreset>("7d");
const usage = ref<PersonalTokenUsage | null>(null);
const loading = ref(true);
const error = ref("");
const ready = ref(false);
const hoveredSegment = ref<"prompt" | "completion" | null>(null);
const activeDayIndex = ref<number | null>(null);
const modelsExpanded = ref(false);

let activeController: AbortController | null = null;
let requestSeq = 0;

const presetIndex = computed(() => presets.findIndex((item) => item.id === preset.value));
const isEmpty = computed(() =>
  Boolean(usage.value && usage.value.total_tokens <= 0 && usage.value.calls <= 0),
);
const provenanceNote = computed(() => {
  const u = usage.value;
  if (!u) return "";
  const parts: string[] = [];
  if (u.estimated_calls > 0) {
    parts.push(
      t("admin.usage.estimatedPart", {
        calls: u.estimated_calls,
        tokens: formatTokenCompact(u.estimated_tokens),
      }),
    );
  }
  if (u.missing_calls > 0) {
    parts.push(t("admin.usage.missingPart", { calls: u.missing_calls }));
  }
  return parts.length ? t("admin.usage.provenanceNote", { detail: parts.join(" · ") }) : "";
});
const totalParts = computed(() =>
  usage.value ? splitTokenAmount(usage.value.total_tokens) : { value: "0", unit: "" },
);

const ioSum = computed(() => {
  if (!usage.value) return 0;
  return usage.value.prompt_tokens + usage.value.completion_tokens;
});

const promptPercent = computed(() => {
  if (!usage.value || ioSum.value <= 0) return 0;
  return (usage.value.prompt_tokens / ioSum.value) * 100;
});

const completionPercent = computed(() => {
  if (!usage.value || ioSum.value <= 0) return 0;
  return (usage.value.completion_tokens / ioSum.value) * 100;
});

const cacheHitRateText = computed(() => {
  const current = usage.value;
  if (!current || current.cached_tokens <= 0 || current.cache_hit_ratio === null) return "";
  return t("portal.settings.usage.cacheHitRate", {
    rate: formatSharePercent(current.cache_hit_ratio),
  });
});

const showTrend = computed(() =>
  Boolean(usage.value && (preset.value === "7d" || preset.value === "30d") && usage.value.days.length > 1),
);

const maxDayTokens = computed(() => {
  const days = usage.value?.days ?? [];
  return days.reduce((max, day) => (day.total_tokens > max ? day.total_tokens : max), 0);
});

const activeDay = computed<TokenUsageDayPoint | null>(() => {
  const idx = activeDayIndex.value;
  if (idx === null || !usage.value) return null;
  return usage.value.days[idx] ?? null;
});

const dateSpanLabel = computed(() => {
  const days = usage.value?.days ?? [];
  if (days.length < 2) return "";
  return `${days[0].label} – ${days[days.length - 1].label}`;
});

const sparseAxisLabels = computed(() => {
  const days = usage.value?.days ?? [];
  if (days.length <= 5) return days.map((d) => d.label);
  const picks = [0, 0.25, 0.5, 0.75, 1].map((ratio) =>
    Math.round(ratio * (days.length - 1)),
  );
  const unique = [...new Set(picks)];
  return unique.map((idx) => days[idx].label);
});

const hasHiddenModels = computed(() => (usage.value?.models.length ?? 0) > DEFAULT_VISIBLE_MODELS);

const visibleModels = computed(() => {
  const models = usage.value?.models ?? [];
  return modelsExpanded.value ? models : models.slice(0, DEFAULT_VISIBLE_MODELS);
});

function dayBarHeight(day: TokenUsageDayPoint): string {
  if (!ready.value || maxDayTokens.value <= 0 || day.total_tokens <= 0) return "0%";
  const pct = (day.total_tokens / maxDayTokens.value) * 100;
  return `${Math.max(4, Math.min(100, pct)).toFixed(2)}%`;
}

function dayAriaLabel(day: TokenUsageDayPoint): string {
  return t("portal.settings.usage.dayBarAria", {
    date: day.dateKey,
    total: formatTokenCompact(day.total_tokens),
    prompt: formatTokenCompact(day.prompt_tokens),
    completion: formatTokenCompact(day.completion_tokens),
    calls: t("portal.settings.usage.callsShort", { n: day.calls }),
  });
}

function modelDisplayName(model: string): string {
  return model.trim() || t("portal.settings.usage.unknownModel");
}

function modelBarWidth(row: TokenUsageModelRow): string {
  if (!ready.value || row.total_tokens <= 0) return "0%";
  return `${Math.max(2, Math.min(100, row.share * 100)).toFixed(2)}%`;
}

function selectPreset(next: TokenUsagePreset) {
  if (next === preset.value) return;
  preset.value = next;
  activeDayIndex.value = null;
  modelsExpanded.value = false;
  void loadUsage();
}

async function loadUsage() {
  activeController?.abort();
  const controller = new AbortController();
  activeController = controller;
  const seq = ++requestSeq;

  loading.value = true;
  error.value = "";
  try {
    const result = await fetchPersonalTokenUsage(
      preset.value,
      authHeaders("GET"),
      controller.signal,
    );
    if (seq !== requestSeq) return;
    if (!result) {
      usage.value = null;
      error.value = t("portal.settings.usage.tokenLoadFailed");
      return;
    }
    usage.value = result;
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(() => {
        if (seq === requestSeq) ready.value = true;
      });
    } else {
      ready.value = true;
    }
  } catch (exc) {
    if (seq !== requestSeq) return;
    if (exc instanceof DOMException && exc.name === "AbortError") return;
    usage.value = null;
    error.value = t("portal.settings.usage.tokenLoadFailed");
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}

onMounted(() => {
  void loadUsage();
});

onUnmounted(() => {
  activeController?.abort();
  activeController = null;
});
</script>

<style scoped>
.token-card {
  --tone-in: var(--atlas-accent);
  --tone-in-start: color-mix(in srgb, var(--atlas-accent) 88%, #1d4ed8);
  --tone-in-end: color-mix(in srgb, var(--atlas-accent) 78%, #818cf8);
  --tone-out: color-mix(in srgb, var(--atlas-success) 82%, var(--atlas-accent));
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
  transition: opacity 0.16s ease;
}

.token-card.is-refreshing {
  opacity: 0.72;
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 12px;
}

.usage-title {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
  line-height: 1.3;
}

.range-switch > button {
  height: 26px;
  padding: 0 10px;
  font-size: 12px;
}

.metric-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-top: -2px;
}

.metric-amount {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px;
  line-height: 1.1;
  color: var(--atlas-fg);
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

.amount-label {
  margin-left: 4px;
  font-size: 13px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
}

.metric-calls {
  flex: none;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
}

.token-empty,
.token-provenance {
  margin: 0;
  padding: 6px 0 2px;
  font-size: 12.5px;
  color: var(--atlas-fg-subtle);
}

.io-track {
  display: flex;
  gap: 2px;
  height: 8px;
  border-radius: 999px;
  background: var(--track-bg);
  border: 1px solid color-mix(in srgb, var(--atlas-fg) 6%, transparent);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.1);
  overflow: hidden;
}

.io-segment {
  height: 100%;
  min-width: 4px;
  transition:
    width 0.55s cubic-bezier(0.16, 1, 0.3, 1),
    filter 0.16s ease,
    opacity 0.16s ease;
}

.io-segment--prompt {
  background: linear-gradient(90deg, var(--tone-in-start) 0%, var(--tone-in-end) 100%);
  border-radius: 999px 0 0 999px;
}

.io-segment--prompt:last-child {
  border-radius: 999px;
}

.io-segment--completion {
  background: var(--tone-out);
  border-radius: 0 999px 999px 0;
}

.io-segment--completion:first-child {
  border-radius: 999px;
}

.token-card.hover-prompt .io-segment--prompt,
.token-card.hover-completion .io-segment--completion {
  filter: brightness(1.08);
}

.token-card.hover-prompt .io-segment--completion,
.token-card.hover-completion .io-segment--prompt {
  opacity: 0.45;
}

.io-legend {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  font-size: 12px;
  color: var(--atlas-fg-muted);
}

.io-legend-main {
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

.swatch--prompt {
  background: var(--tone-in);
}

.swatch--completion {
  background: var(--tone-out);
}

.legend-num {
  color: var(--atlas-fg);
  font-weight: 500;
}

.legend-cached {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
  color: var(--atlas-fg-muted);
}

.cache-rate {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
  color: var(--atlas-accent);
  background: color-mix(in srgb, var(--atlas-accent) 12%, transparent);
}

.sub-section {
  display: grid;
  gap: 10px;
  padding-top: 14px;
  border-top: 1px solid color-mix(in srgb, var(--atlas-fg) 7%, transparent);
}

.sub-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
  min-height: 18px;
}

.sub-title {
  font-size: 12px;
  font-weight: 550;
  color: var(--atlas-fg-muted);
}

.sub-meta {
  font-size: 12px;
  color: var(--atlas-fg-subtle);
}

.trend-readout {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  font-size: 11.5px;
  color: var(--atlas-fg-subtle);
}

.trend-readout.is-focused {
  color: var(--atlas-fg-muted);
}

.trend-readout strong {
  font-weight: 600;
  color: var(--atlas-fg);
}

.readout-sep {
  opacity: 0.5;
}

.trend-plot {
  position: relative;
  height: 76px;
  padding-top: 4px;
  border-bottom: 1px solid color-mix(in srgb, var(--atlas-fg) 8%, transparent);
}

.trend-gridline {
  pointer-events: none;
  position: absolute;
  left: 0;
  right: 0;
  top: 50%;
  border-top: 1px dashed color-mix(in srgb, var(--atlas-fg) 7%, transparent);
}

.trend-bars {
  position: relative;
  z-index: 1;
  display: flex;
  align-items: stretch;
  gap: 6px;
  height: 100%;
}

.trend-plot.is-dense .trend-bars {
  gap: 2px;
}

.trend-col {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  align-items: flex-end;
  justify-content: center;
  padding: 0;
  border: none;
  border-radius: 6px 6px 0 0;
  background: transparent;
  cursor: pointer;
  transition: background 0.14s ease, opacity 0.14s ease;
}

.trend-col:hover,
.trend-col:focus-visible,
.trend-col.is-active {
  background: color-mix(in srgb, var(--atlas-fg) 5%, transparent);
  outline: none;
}

.trend-col:focus-visible {
  box-shadow: inset 0 0 0 1.5px var(--atlas-accent);
}

.trend-plot.has-active .trend-col:not(.is-active) {
  opacity: 0.55;
}

.trend-stack {
  width: min(20px, 78%);
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
  border-radius: 4px 4px 1px 1px;
  overflow: hidden;
  transition: height 0.45s cubic-bezier(0.16, 1, 0.3, 1);
}

.trend-plot.is-dense .trend-stack {
  width: 100%;
  border-radius: 3px 3px 1px 1px;
}

.trend-col.is-zero .trend-stack {
  height: 2px !important;
  background: color-mix(in srgb, var(--atlas-fg) 10%, transparent);
  border-radius: 999px;
}

.trend-part {
  display: block;
  width: 100%;
  min-height: 2px;
}

.trend-part--prompt {
  background: linear-gradient(180deg, var(--tone-in-end) 0%, var(--tone-in-start) 100%);
}

.trend-part--completion {
  background: var(--tone-out);
}

.trend-axis {
  display: flex;
  font-size: 11px;
  color: var(--atlas-fg-subtle);
  margin-top: -4px;
}

.trend-axis--cols {
  gap: 6px;
}

.trend-axis--cols > span {
  flex: 1 1 0;
  text-align: center;
  transition: color 0.14s ease;
}

.trend-axis--cols > span.is-active {
  color: var(--atlas-fg);
  font-weight: 550;
}

.trend-axis--sparse {
  justify-content: space-between;
}

.model-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 12px;
}

.model-item {
  display: grid;
  gap: 5px;
}

.model-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}

.model-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 550;
  color: var(--atlas-fg);
}

.model-nums {
  flex: none;
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
}

.model-total {
  font-size: 13px;
  font-weight: 600;
  color: var(--atlas-fg);
}

.model-share {
  min-width: 34px;
  text-align: right;
  font-size: 11.5px;
  color: var(--atlas-fg-muted);
}

.model-bar-track {
  height: 4px;
  border-radius: 999px;
  background: var(--track-bg);
  overflow: hidden;
}

.model-bar-fill {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--tone-in-start) 0%, var(--tone-in-end) 100%);
  transition: width 0.5s cubic-bezier(0.16, 1, 0.3, 1);
}

.model-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  font-size: 11.5px;
  color: var(--atlas-fg-subtle);
}

.meta-dot {
  opacity: 0.6;
}

.models-toggle {
  justify-self: start;
  padding: 2px 0;
  border: none;
  background: none;
  font-size: 12px;
  font-weight: 500;
  color: var(--atlas-accent);
  cursor: pointer;
}

.models-toggle:hover {
  text-decoration: underline;
}

.token-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 4px 0;
}

.err {
  font-size: 13px;
  color: var(--atlas-danger);
}

.retry-btn {
  flex: none;
}

.token-skeleton {
  display: grid;
  gap: 14px;
}

.sk-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.sk-bars {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  align-items: end;
  gap: 10px;
  height: 60px;
  padding-top: 8px;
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
  animation: token-shimmer 1.5s ease-in-out infinite;
}

.sk-hero { width: 156px; height: 26px; }
.sk-calls { width: 64px; height: 14px; }
.sk-bar { width: 100%; height: 8px; }
.sk-foot-l { width: 148px; height: 12px; }
.sk-foot-r { width: 112px; height: 12px; }
.sk-col { width: 100%; border-radius: 4px; }
.sk-col:nth-child(1) { height: 42%; }
.sk-col:nth-child(2) { height: 70%; }
.sk-col:nth-child(3) { height: 55%; }
.sk-col:nth-child(4) { height: 88%; }
.sk-col:nth-child(5) { height: 60%; }
.sk-col:nth-child(6) { height: 36%; }
.sk-col:nth-child(7) { height: 76%; }

@keyframes token-shimmer {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(100%); }
}

@media (max-width: 520px) {
  .token-card {
    padding: 16px 16px 15px;
  }

  .amount-num {
    font-size: 24px;
  }

  .legend-cached {
    margin-left: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .io-segment,
  .trend-stack,
  .model-bar-fill {
    transition: none;
  }

  .sk::after {
    animation: none;
  }
}
</style>
