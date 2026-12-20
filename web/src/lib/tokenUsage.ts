import { apiFetch } from "@/api/client";
import type { ModelUsage, TimeBucket } from "@/composables/useUsageStats";
import { compareText, formatTokens } from "@/lib/formatNumber";

export type TokenUsagePreset = "today" | "7d" | "30d" | "all";

export const TOKEN_USAGE_PRESETS: readonly TokenUsagePreset[] = ["today", "7d", "30d", "all"];

export interface UsageDateRange {
  start: string;
  end: string;
  tzOffsetMinutes: number;
  dateKeys: string[];
}

export interface TokenUsageDayPoint {
  dateKey: string;
  label: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
}

export interface TokenUsageModelRow {
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  calls: number;
  share: number;
}

export interface PersonalTokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  estimated_tokens: number;
  estimated_calls: number;
  missing_calls: number;
  calls: number;
  cache_hit_ratio: number | null;
  days: TokenUsageDayPoint[];
  models: TokenUsageModelRow[];
}

export interface RawPersonalUsageResponse {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  cached_tokens?: number;
  estimated_tokens?: number;
  estimated_calls?: number;
  missing_calls?: number;
  calls?: number;
  buckets?: TimeBucket[];
  models?: ModelUsage[];
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

export function localDateKey(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

export function shortDateLabel(dateKey: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateKey);
  if (!match) return dateKey;
  return `${Number(match[2])}/${Number(match[3])}`;
}

function nonNegInt(value: unknown): number {
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) return 0;
  return Math.round(num);
}

/**
 * 构建个人 Token 用量查询窗口（本地日历日 → UTC ISO 边界 + 时区偏移）。
 * `all` 返回 null，表示拉取全量累计汇总。
 */
export function buildUsageRange(
  preset: TokenUsagePreset,
  now: Date = new Date(),
): UsageDateRange | null {
  if (preset === "all") return null;

  const dayCount = preset === "today" ? 1 : preset === "7d" ? 7 : 30;
  const startLocal = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() - (dayCount - 1),
    0,
    0,
    0,
    0,
  );
  const endLocal = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
    23,
    59,
    59,
    999,
  );

  const dateKeys: string[] = [];
  const cursor = new Date(startLocal);
  for (let i = 0; i < dayCount; i++) {
    dateKeys.push(localDateKey(cursor));
    cursor.setDate(cursor.getDate() + 1);
  }

  const rawOffset = -now.getTimezoneOffset();
  const tzOffsetMinutes = rawOffset === 0 ? 0 : Math.max(-840, Math.min(840, rawOffset));

  return {
    start: `${startLocal.toISOString().slice(0, 19)}+00:00`,
    // 对齐后端 datetime.now(UTC).isoformat() 格式，覆盖今日最后一秒全部微秒且不受客户端时钟微偏影响。
    end: `${endLocal.toISOString().slice(0, 19)}.999999+00:00`,
    tzOffsetMinutes,
    dateKeys,
  };
}

/** 紧凑 token 展示（支持 K / M / B），用于卡片指标与柱图坐标。 */
export function formatTokenCompact(tokens: number): string {
  const n = nonNegInt(tokens);
  if (n >= 1_000_000_000) {
    return `${(n / 1_000_000_000).toFixed(2).replace(/\.?0+$/, "")}B`;
  }
  return formatTokens(n);
}

/** 拆分数值与单位（K / M / B），与存储卡主指标基线排版保持一致。 */
export function splitTokenAmount(tokens: number): { value: string; unit: string } {
  const formatted = formatTokenCompact(tokens);
  const match = /^([\d.]+)([KMB])$/.exec(formatted);
  if (!match) return { value: formatted, unit: "" };
  return { value: match[1], unit: match[2] };
}

/** 占比百分比（0..1 → 文本），支持极小非零占比展示。 */
export function formatSharePercent(ratio: number | null): string {
  if (ratio === null || !Number.isFinite(ratio) || ratio <= 0) return "0%";
  const pct = Math.min(100, ratio * 100);
  if (pct < 0.1) return "< 0.1%";
  if (pct >= 10) return `${Math.round(pct)}%`;
  return `${pct.toFixed(1).replace(/\.0$/, "")}%`;
}

function collectBucketModels(buckets: TimeBucket[]): Omit<TokenUsageModelRow, "share">[] {
  const byModel = new Map<string, Omit<TokenUsageModelRow, "share">>();
  for (const bucket of buckets) {
    const modelsData = bucket.models ?? {};
    const entries: ModelUsage[] = Array.isArray(modelsData)
      ? modelsData
      : Object.entries(modelsData).map(([model, stats]) => ({
          model,
          ...stats,
        }));
    for (const item of entries) {
      const name = String(item.model || "").trim();
      const prompt = nonNegInt(item.prompt_tokens);
      const completion = nonNegInt(item.completion_tokens);
      const total = nonNegInt(item.total_tokens);
      const cached = nonNegInt(item.cached_tokens);
      const calls = nonNegInt(item.calls);
      const existing = byModel.get(name);
      if (existing) {
        existing.prompt_tokens += prompt;
        existing.completion_tokens += completion;
        existing.total_tokens += total;
        existing.cached_tokens += cached;
        existing.calls += calls;
      } else {
        byModel.set(name, {
          model: name,
          prompt_tokens: prompt,
          completion_tokens: completion,
          total_tokens: total,
          cached_tokens: cached,
          calls,
        });
      }
    }
  }
  return [...byModel.values()];
}

function sortModelsWithShare(
  rows: Omit<TokenUsageModelRow, "share">[],
  totalTokens: number,
): TokenUsageModelRow[] {
  return [...rows]
    .sort((a, b) => b.total_tokens - a.total_tokens || compareText(a.model, b.model))
    .map((row) => ({
      ...row,
      share: totalTokens > 0 ? Math.min(1, row.total_tokens / totalTokens) : 0,
    }));
}

/** 归一化 `/api/usage` 的区间分桶响应与全量累计响应。 */
export function normalizePersonalTokenUsage(
  raw: RawPersonalUsageResponse,
  dateKeys: readonly string[] = [],
): PersonalTokenUsage {
  if (Array.isArray(raw.buckets)) {
    const buckets = raw.buckets;
    const byBucket = new Map<string, TimeBucket>();
    let bucketPrompt = 0;
    let bucketCompletion = 0;
    let bucketTotal = 0;
    let bucketCached = 0;
    let bucketEstimatedTokens = 0;
    let bucketEstimatedCalls = 0;
    let bucketMissingCalls = 0;
    let bucketCalls = 0;

    for (const b of buckets) {
      byBucket.set(b.bucket, b);
      bucketPrompt += nonNegInt(b.prompt_tokens);
      bucketCompletion += nonNegInt(b.completion_tokens);
      bucketTotal += nonNegInt(b.total_tokens);
      bucketCached += nonNegInt(b.cached_tokens);
      bucketEstimatedTokens += nonNegInt(b.estimated_tokens);
      bucketEstimatedCalls += nonNegInt(b.estimated_calls);
      bucketMissingCalls += nonNegInt(b.missing_calls);
      bucketCalls += nonNegInt(b.calls);
    }

    // 并入后端返回的全部桶键，避免跨夏令时切换时边缘日桶被静默丢弃。
    const keys =
      dateKeys.length > 0
        ? [...new Set([...dateKeys, ...buckets.map((b) => b.bucket)])].sort()
        : [...new Set(buckets.map((b) => b.bucket))].sort();
    const days: TokenUsageDayPoint[] = keys.map((dateKey) => {
      const hit = byBucket.get(dateKey);
      return {
        dateKey,
        label: shortDateLabel(dateKey),
        prompt_tokens: nonNegInt(hit?.prompt_tokens),
        completion_tokens: nonNegInt(hit?.completion_tokens),
        total_tokens: nonNegInt(hit?.total_tokens),
        cached_tokens: nonNegInt(hit?.cached_tokens),
        calls: nonNegInt(hit?.calls),
      };
    });

    const promptTokens = raw.prompt_tokens !== undefined ? nonNegInt(raw.prompt_tokens) : bucketPrompt;
    const completionTokens =
      raw.completion_tokens !== undefined ? nonNegInt(raw.completion_tokens) : bucketCompletion;
    const totalTokens = raw.total_tokens !== undefined ? nonNegInt(raw.total_tokens) : bucketTotal;
    const cachedTokens = raw.cached_tokens !== undefined ? nonNegInt(raw.cached_tokens) : bucketCached;
    const estimatedTokens =
      raw.estimated_tokens !== undefined ? nonNegInt(raw.estimated_tokens) : bucketEstimatedTokens;
    const estimatedCalls =
      raw.estimated_calls !== undefined ? nonNegInt(raw.estimated_calls) : bucketEstimatedCalls;
    const missingCalls =
      raw.missing_calls !== undefined ? nonNegInt(raw.missing_calls) : bucketMissingCalls;
    const calls = raw.calls !== undefined ? nonNegInt(raw.calls) : bucketCalls;

    return {
      prompt_tokens: promptTokens,
      completion_tokens: completionTokens,
      total_tokens: totalTokens,
      cached_tokens: cachedTokens,
      estimated_tokens: estimatedTokens,
      estimated_calls: estimatedCalls,
      missing_calls: missingCalls,
      calls,
      cache_hit_ratio: promptTokens > 0 ? Math.min(1, cachedTokens / promptTokens) : null,
      days,
      models: sortModelsWithShare(collectBucketModels(buckets), totalTokens),
    };
  }

  const rawModels = Array.isArray(raw.models) ? raw.models : [];
  const merged = new Map<string, Omit<TokenUsageModelRow, "share">>();
  let sumPrompt = 0;
  let sumCompletion = 0;
  let sumTotal = 0;
  let sumCached = 0;
  let sumEstimatedTokens = 0;
  let sumEstimatedCalls = 0;
  let sumMissingCalls = 0;
  let sumCalls = 0;

  for (const item of rawModels) {
    const name = String(item.model || "").trim();
    const prompt = nonNegInt(item.prompt_tokens);
    const completion = nonNegInt(item.completion_tokens);
    const total = nonNegInt(item.total_tokens);
    const cached = nonNegInt(item.cached_tokens);
    const calls = nonNegInt(item.calls);
    sumPrompt += prompt;
    sumCompletion += completion;
    sumTotal += total;
    sumCached += cached;
    sumEstimatedTokens += nonNegInt(item.estimated_tokens);
    sumEstimatedCalls += nonNegInt(item.estimated_calls);
    sumMissingCalls += nonNegInt(item.missing_calls);
    sumCalls += calls;
    const existing = merged.get(name);
    if (existing) {
      existing.prompt_tokens += prompt;
      existing.completion_tokens += completion;
      existing.total_tokens += total;
      existing.cached_tokens += cached;
      existing.calls += calls;
    } else {
      merged.set(name, {
        model: name,
        prompt_tokens: prompt,
        completion_tokens: completion,
        total_tokens: total,
        cached_tokens: cached,
        calls,
      });
    }
  }

  const promptTokens = raw.prompt_tokens !== undefined ? nonNegInt(raw.prompt_tokens) : sumPrompt;
  const completionTokens =
    raw.completion_tokens !== undefined ? nonNegInt(raw.completion_tokens) : sumCompletion;
  const totalTokens = raw.total_tokens !== undefined ? nonNegInt(raw.total_tokens) : sumTotal;
  const cachedTokens = raw.cached_tokens !== undefined ? nonNegInt(raw.cached_tokens) : sumCached;
  const estimatedTokens =
    raw.estimated_tokens !== undefined ? nonNegInt(raw.estimated_tokens) : sumEstimatedTokens;
  const estimatedCalls =
    raw.estimated_calls !== undefined ? nonNegInt(raw.estimated_calls) : sumEstimatedCalls;
  const missingCalls =
    raw.missing_calls !== undefined ? nonNegInt(raw.missing_calls) : sumMissingCalls;
  const calls = raw.calls !== undefined ? nonNegInt(raw.calls) : sumCalls;

  return {
    prompt_tokens: promptTokens,
    completion_tokens: completionTokens,
    total_tokens: totalTokens,
    cached_tokens: cachedTokens,
    estimated_tokens: estimatedTokens,
    estimated_calls: estimatedCalls,
    missing_calls: missingCalls,
    calls,
    cache_hit_ratio: promptTokens > 0 ? Math.min(1, cachedTokens / promptTokens) : null,
    days: [],
    models: sortModelsWithShare([...merged.values()], totalTokens),
  };
}

export async function fetchPersonalTokenUsage(
  preset: TokenUsagePreset,
  headers: Record<string, string>,
  signal?: AbortSignal,
  now?: Date,
): Promise<PersonalTokenUsage | null> {
  const range = buildUsageRange(preset, now);
  let url = "/api/usage";
  if (range) {
    const params = new URLSearchParams({
      start: range.start,
      end: range.end,
      group_by: "day",
      tz_offset: String(range.tzOffsetMinutes),
    });
    url = `/api/usage?${params}`;
  }
  const res = await apiFetch(url, { auth: false, headers, signal });
  if (!res.ok) return null;
  const payload = (await res.json()) as RawPersonalUsageResponse;
  return normalizePersonalTokenUsage(payload, range?.dateKeys ?? []);
}
