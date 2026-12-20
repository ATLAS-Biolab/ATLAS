import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { formatBytes } from "@/lib/formatNumber";

export type QuotaMode = "inherit" | "custom" | "unlimited";
export type QuotaSource = "default" | "custom" | "unlimited";
export type QuotaUnit = "B" | "MiB" | "GiB" | "TiB";

/** `GET /api/filesystem/quota`。 */
export interface StorageQuota {
  used_bytes: number;
  /** null = 不限 */
  quota_bytes: number | null;
  quota_source: QuotaSource;
  file_count: number;
  /** 各工作区中最早的一次扫描；无已扫描工作区时为 null */
  scanned_at: string | null;
  /** 仍有工作区未扫描或在排队：用量可能偏低或含估算 */
  pending: boolean;
}

/** 管理端用户列表里的 `storage`：多带管理员设置的原始例外模式。 */
export interface AdminStorageQuota extends StorageQuota {
  quota_mode: QuotaMode;
  custom_quota_bytes: number | null;
}

export type QuotaState = "unlimited" | "normal" | "warning" | "over";

export const MIB = 1024 ** 2;
export const GIB = 1024 ** 3;
export const TIB = 1024 ** 4;
const UNIT_MULTIPLIER: Record<QuotaUnit, bigint> = {
  B: 1n,
  MiB: BigInt(MIB),
  GiB: BigInt(GIB),
  TiB: BigInt(TIB),
};
const MAX_SAFE_BIGINT = BigInt(Number.MAX_SAFE_INTEGER);

/** Parse a non-negative decimal string + binary unit into exact safe integer bytes. */
export function parseQuotaInputToBytes(raw: string, unit: QuotaUnit): number | null {
  const trimmed = raw.trim();
  if (!trimmed || !/^\d+(?:\.\d+)?$/.test(trimmed)) return null;
  const [intPart, fracPart = ""] = trimmed.split(".");
  const scale = 10n ** BigInt(fracPart.length);
  const numerator = BigInt(`${intPart}${fracPart}`) * UNIT_MULTIPLIER[unit];
  if (numerator % scale !== 0n) return null;
  const bytes = numerator / scale;
  if (bytes < 0n || bytes > MAX_SAFE_BIGINT) return null;
  return Number(bytes);
}

/** Pick the largest binary unit that divides ``bytes`` cleanly (falls back to GiB or B). */
export function splitBytesForInput(bytes: number): { value: string; unit: QuotaUnit } {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return { value: "", unit: "GiB" };
  if (bytes === 0) return { value: "0", unit: "GiB" };
  const big = BigInt(bytes);
  for (const unit of ["TiB", "GiB", "MiB", "B"] as const) {
    const mult = UNIT_MULTIPLIER[unit];
    if (big % mult === 0n) return { value: (big / mult).toString(), unit };
  }
  return { value: String(bytes), unit: "B" };
}
/** 用量条变警示色的比例。 */
export const QUOTA_WARN_RATIO = 0.9;

/** 已用占比，限额为 0 时视为已满；不限额返回 null。超过上限时停在 1。 */
export function quotaRatio(quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">): number | null {
  if (quota.quota_bytes === null) return null;
  if (quota.quota_bytes <= 0) return 1;
  return Math.min(1, Math.max(0, quota.used_bytes / quota.quota_bytes));
}

/** 已用达到或超过上限。不限额永远不是超额。 */
export function quotaIsOver(quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">): boolean {
  if (quota.quota_bytes === null) return false;
  if (quota.quota_bytes <= 0) return true;
  return quota.used_bytes >= quota.quota_bytes;
}

/** 语义状态：供用量可视化统一切换配色、徽章与提示。 */
export function quotaState(quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">): QuotaState {
  if (quota.quota_bytes === null) return "unlimited";
  if (quotaIsOver(quota)) return "over";
  const ratio = quotaRatio(quota);
  if (ratio !== null && ratio >= QUOTA_WARN_RATIO) return "warning";
  return "normal";
}

/** 剩余可用字节；不限额返回 null，已满或超额返回 0。 */
export function quotaRemainingBytes(
  quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">,
): number | null {
  if (quota.quota_bytes === null) return null;
  return Math.max(0, quota.quota_bytes - Math.max(0, quota.used_bytes));
}

/** 超出上限的字节数；未超额或不限额返回 0。 */
export function quotaExcessBytes(quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">): number {
  if (quota.quota_bytes === null) return 0;
  return Math.max(0, Math.max(0, quota.used_bytes) - Math.max(0, quota.quota_bytes));
}

/** 已用百分比文本；不限额返回 null。支持极小非零占比与超额百分比展示。 */
export function formatQuotaPercent(
  quota: Pick<StorageQuota, "used_bytes" | "quota_bytes">,
): string | null {
  if (quota.quota_bytes === null) return null;
  if (quota.quota_bytes <= 0) return "100%";
  const used = Math.max(0, quota.used_bytes);
  if (used === 0) return "0%";
  const raw = (used / quota.quota_bytes) * 100;
  if (raw < 0.1) return "< 0.1%";
  if (raw >= 1000) return "> 999%";
  if (raw >= 100) return `${Math.round(raw)}%`;
  const fixed = raw.toFixed(1);
  return `${raw >= 10 ? fixed.replace(/\.0$/, "") : fixed}%`;
}

/** 横条满格：不限额为 1；有限额时以限额为满格，超额不再把坐标轴撑到已用量。 */
export function quotaChartMax(quota: Pick<StorageQuota, "quota_bytes">): number {
  if (quota.quota_bytes === null || quota.quota_bytes <= 0) return 1;
  return quota.quota_bytes;
}

/** 用量数字：未到 1 GiB 沿用文件面板的 B/KB/MB；达到 1 GiB 起固定两位小数。 */
export function formatStorageAmount(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes >= GIB * 1024) return `${(bytes / (GIB * 1024)).toFixed(2)} TB`;
  if (bytes >= GIB) return `${(bytes / GIB).toFixed(2)} GB`;
  return formatBytes(bytes);
}

/** 拆分数值与单位，方便主视觉指标做字号与基线排版。 */
export function splitStorageAmount(bytes: number): { value: string; unit: string } {
  const formatted = formatStorageAmount(bytes);
  const idx = formatted.indexOf(" ");
  if (idx === -1) return { value: formatted, unit: "" };
  return { value: formatted.slice(0, idx), unit: formatted.slice(idx + 1) };
}

/** 设置 → 用量底部：`49 MB/无限制` 或 `1.50 GB/20.00 GB`。 */
export function quotaMeterLabel(
  quota: Pick<StorageQuota, "used_bytes" | "quota_bytes"> & { pending?: boolean },
): string {
  const used = formatStorageAmount(quota.used_bytes);
  const limit =
    quota.quota_bytes === null
      ? t("files.quotaNoLimit")
      : formatStorageAmount(quota.quota_bytes);
  const usage = `${used}/${limit}`;
  return quota.pending ? t("files.quotaPending", { usage }) : usage;
}

export function quotaUsageText(
  quota: Pick<StorageQuota, "used_bytes" | "quota_bytes"> & { pending?: boolean },
): string {
  const used = formatBytes(quota.used_bytes);
  const usage =
    quota.quota_bytes === null
      ? t("files.quotaUsedOnly", { used })
      : t("files.quotaUsed", { used, quota: formatBytes(quota.quota_bytes) });
  return quota.pending ? t("files.quotaPending", { usage }) : usage;
}

/** 507 `quota_exceeded` 的 detail → 提示文案；其他错误返回 null。 */
export function quotaExceededText(detail: unknown): string | null {
  if (!detail || typeof detail !== "object") return null;
  const { code, used_bytes, quota_bytes } = detail as {
    code?: string;
    used_bytes?: number;
    quota_bytes?: number;
  };
  if (code !== "quota_exceeded") return null;
  return t("files.quotaExceeded", {
    used: formatBytes(Number(used_bytes) || 0),
    quota: formatBytes(Number(quota_bytes) || 0),
  });
}

export async function fetchStorageQuota(headers: Record<string, string>): Promise<StorageQuota | null> {
  const res = await apiFetch("/api/filesystem/quota", { auth: false, headers });
  if (!res.ok) return null;
  return (await res.json()) as StorageQuota;
}
