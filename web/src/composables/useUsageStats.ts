import { computed, getCurrentInstance, onUnmounted, ref, watch } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { formatTokens } from "@/lib/formatNumber";
import { buildUsageRange, localDateKey, type UsageDateRange } from "@/lib/tokenUsage";

export { formatTokens };

/* ------------------------------------------------------------------ */
/*  Types                                                              */
/* ------------------------------------------------------------------ */

export interface ModelUsage {
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
}

export interface TimeBucket {
  bucket: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
  models: Record<string, Omit<ModelUsage, "model">> | ModelUsage[];
}

export interface TimeRangeSummary {
  buckets: TimeBucket[];
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
}

export interface GlobalUserUsage {
  username: string;
  nickname?: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
  models?: ModelUsage[];
}

export interface GlobalSummary {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
  scope?: string;
  users: GlobalUserUsage[];
  models: ModelUsage[];
}

export type Preset = "today" | "7d" | "30d" | "custom";
export type GroupBy = "day" | "week" | "month";

/* ------------------------------------------------------------------ */
/*  Timezone-aware date range helpers                                  */
/* ------------------------------------------------------------------ */

function localTzOffsetMinutes(d: Date): number {
  const raw = -d.getTimezoneOffset();
  return raw === 0 ? 0 : Math.max(-840, Math.min(840, raw));
}

function enumerateLocalDateKeys(start: Date, end: Date): string[] {
  const keys: string[] = [];
  const cur = new Date(start.getFullYear(), start.getMonth(), start.getDate());
  const last = new Date(end.getFullYear(), end.getMonth(), end.getDate());
  for (let i = 0; cur <= last; i++) {
    // 超过 1 年直接返回空数组，由调用方按后端返回的实际桶键绘制，避免截断第 366 天之后的数据。
    if (i >= 366) return [];
    keys.push(localDateKey(cur));
    cur.setDate(cur.getDate() + 1);
  }
  return keys;
}

export type ResolvedUsageRange =
  | { ok: true; range: UsageDateRange }
  | { ok: false; error: string };

/**
 * 解析管理端用量时间窗：
 * - today / 7d / 30d 与个人用量共用 buildUsageRange（含今日 1/7/30 个本地自然日）。
 * - custom 按本地 datetime-local 解析，校验 start <= end，输出带 +00:00 的 UTC ISO 与 tz_offset。
 */
export function resolveAdminUsageRange(
  preset: Preset,
  customStart: string,
  customEnd: string,
  now: Date = new Date(),
): ResolvedUsageRange {
  if (preset !== "custom") {
    return { ok: true, range: buildUsageRange(preset, now)! };
  }
  const hasStart = customStart.trim().length > 0;
  const hasEnd = customEnd.trim().length > 0;
  if (!hasStart && !hasEnd) {
    return { ok: true, range: buildUsageRange("7d", now)! };
  }
  const endDate = hasEnd
    ? new Date(customEnd)
    : new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59, 999);
  if (Number.isNaN(endDate.getTime())) {
    return { ok: false, error: t("admin.usage.invalidRange") };
  }
  const startDate = hasStart
    ? new Date(customStart)
    : new Date(endDate.getFullYear(), endDate.getMonth(), endDate.getDate() - 6, 0, 0, 0, 0);
  if (Number.isNaN(startDate.getTime())) {
    return { ok: false, error: t("admin.usage.invalidRange") };
  }
  if (startDate.getTime() > endDate.getTime()) {
    return { ok: false, error: t("admin.usage.invalidRange") };
  }
  const endNormalized = new Date(endDate.getTime());
  if (hasEnd && customEnd.trim().length <= 16 && endNormalized.getSeconds() === 0) {
    endNormalized.setSeconds(59, 999);
  }
  return {
    ok: true,
    range: {
      start: `${startDate.toISOString().slice(0, 19)}+00:00`,
      end: `${endNormalized.toISOString().slice(0, 19)}.999999+00:00`,
      tzOffsetMinutes: localTzOffsetMinutes(endNormalized),
      dateKeys: enumerateLocalDateKeys(startDate, endNormalized),
    },
  };
}

/* ------------------------------------------------------------------ */
/*  Admin composable                                                   */
/* ------------------------------------------------------------------ */

export function useAdminUsageStats() {
  const preset = ref<Preset>("7d");
  const groupBy = ref<GroupBy>("day");
  const customStart = ref("");
  const customEnd = ref("");
  const selectedUsers = ref<string[]>([]);

  const loading = ref(false);
  const trendLoading = ref(false);
  const error = ref("");
  const trendError = ref("");
  const globalData = ref<GlobalSummary | null>(null);
  const trendData = ref<TimeRangeSummary | null>(null);
  const activeRange = ref<UsageDateRange | null>(null);

  let globalController: AbortController | null = null;
  let trendController: AbortController | null = null;
  let globalSeq = 0;
  let trendSeq = 0;

  const dateRange = computed(() => {
    if (activeRange.value) return activeRange.value;
    const resolved = resolveAdminUsageRange(preset.value, customStart.value, customEnd.value);
    return resolved.ok ? resolved.range : buildUsageRange("7d")!;
  });

  async function fetchTrend(rangeOverride?: UsageDateRange) {
    trendController?.abort();
    const range = rangeOverride ?? activeRange.value;
    if (!range) return;
    const controller = new AbortController();
    trendController = controller;
    const seq = ++trendSeq;
    trendLoading.value = true;
    trendError.value = "";
    const trendParams = new URLSearchParams({
      start: range.start,
      end: range.end,
      group_by: groupBy.value,
      tz_offset: String(range.tzOffsetMinutes),
    });
    for (const u of selectedUsers.value) trendParams.append("usernames", u);
    try {
      const res = await apiFetch(`/api/auth/admin/usage/trend?${trendParams}`, {
        signal: controller.signal,
      });
      if (seq !== trendSeq) return;
      if (!res.ok) {
        trendData.value = null;
        trendError.value = t("common.error.withStatus", {
          message: t("admin.usage.trendLoadFailed"),
          status: res.status,
        });
        return;
      }
      const data = (await res.json()) as TimeRangeSummary;
      if (seq !== trendSeq) return;
      trendData.value = data;
    } catch (exc) {
      if (seq !== trendSeq) return;
      if (exc instanceof DOMException && exc.name === "AbortError") return;
      trendData.value = null;
      trendError.value = exc instanceof Error ? exc.message : t("admin.usage.trendLoadFailed");
    } finally {
      if (seq === trendSeq) trendLoading.value = false;
    }
  }

  async function fetchGlobalUsage() {
    globalController?.abort();
    trendController?.abort();
    trendSeq += 1;
    trendLoading.value = false;
    const resolved = resolveAdminUsageRange(
      preset.value,
      customStart.value,
      customEnd.value,
      new Date(),
    );
    if (!resolved.ok) {
      error.value = resolved.error;
      globalData.value = null;
      trendData.value = null;
      trendError.value = "";
      loading.value = false;
      return;
    }
    const range = resolved.range;
    activeRange.value = range;
    const controller = new AbortController();
    globalController = controller;
    const seq = ++globalSeq;
    loading.value = true;
    error.value = "";
    trendError.value = "";
    try {
      const params = new URLSearchParams({
        start: range.start,
        end: range.end,
        tz_offset: String(range.tzOffsetMinutes),
      });
      const res = await apiFetch(`/api/auth/admin/usage?${params}`, {
        signal: controller.signal,
      });
      if (seq !== globalSeq) return;
      if (!res.ok) {
        globalData.value = null;
        trendData.value = null;
        error.value =
          res.status === 403
            ? t("common.error.adminRequired")
            : t("common.error.withStatus", { message: t("common.error.load"), status: res.status });
        return;
      }
      const data = (await res.json()) as GlobalSummary;
      if (seq !== globalSeq) return;
      globalData.value = data;
      await fetchTrend(range);
    } catch (exc) {
      if (seq !== globalSeq) return;
      if (exc instanceof DOMException && exc.name === "AbortError") return;
      globalData.value = null;
      trendData.value = null;
      error.value = exc instanceof Error ? exc.message : t("common.error.load");
    } finally {
      if (seq === globalSeq) loading.value = false;
    }
  }

  watch([preset, groupBy, customStart, customEnd], () => {
    void fetchGlobalUsage();
  });
  watch(
    selectedUsers,
    () => {
      if (globalData.value) void fetchTrend();
    },
    { deep: true },
  );

  if (getCurrentInstance()) {
    onUnmounted(() => {
      globalSeq += 1;
      trendSeq += 1;
      globalController?.abort();
      trendController?.abort();
    });
  }

  return {
    preset,
    groupBy,
    customStart,
    customEnd,
    selectedUsers,
    loading,
    trendLoading,
    error,
    trendError,
    globalData,
    trendData,
    activeRange,
    dateRange,
    fetchGlobalUsage,
    fetchTrend,
    formatTokens,
  };
}
