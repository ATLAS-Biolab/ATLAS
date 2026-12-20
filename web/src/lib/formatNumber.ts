import { locale } from "@/i18n";

/** 带千分位的整数/小数，locale 由 i18n 提供。 */
export function formatCount(n: number, options: Intl.NumberFormatOptions = {}): string {
  if (!Number.isFinite(n)) return "";
  return new Intl.NumberFormat(locale.value, options).format(n);
}

/** token 数量缩写（K/M），单位符号与语言无关。 */
export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}

/** 字节数（1024 进制，与文件面板容量一致）。 */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = value >= 10 ? 0 : 1;
  return `${value.toFixed(digits)} ${units[unit]}`;
}

/** 文本排序用 collator，替代裸 localeCompare。 */
export function collator(): Intl.Collator {
  return new Intl.Collator(locale.value);
}

export function compareText(a: string, b: string): number {
  return collator().compare(a, b);
}
