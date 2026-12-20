import { t } from "@/i18n";
import { formatDate, formatDateTime } from "@/lib/formatTime";

const MS_PER_DAY = 86_400_000;

export function skillUpdatedStamp(value?: string | null): string {
  return (value || "").trim();
}

function parseStamp(value?: string | null): Date | null {
  const raw = skillUpdatedStamp(value);
  if (!raw) return null;
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? null : date;
}

function startOfLocalDay(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/** Local calendar-day offset: 0 today, 1 yesterday, negative if in the future. */
export function skillUpdatedLocalDayOffset(value?: string | null, now = new Date()): number | null {
  const date = parseStamp(value);
  if (!date) return null;
  return Math.round((startOfLocalDay(now) - startOfLocalDay(date)) / MS_PER_DAY);
}

export function skillUpdatedAbsolute(value?: string | null): string {
  const raw = skillUpdatedStamp(value);
  return raw ? formatDateTime(raw) : "";
}

export function skillUpdatedDay(value?: string | null): string {
  const raw = skillUpdatedStamp(value);
  return raw ? formatDate(raw) : "";
}

/** Card label: yesterday → 「昨日更新」; otherwise 「更新于 {date}」 (day precision). */
export function skillUpdatedCardLabel(value?: string | null): string {
  const offset = skillUpdatedLocalDayOffset(value);
  if (offset === null) return "";
  if (offset === 1) return t("portal.skills.updatedYesterday");
  const day = skillUpdatedDay(value);
  return day ? t("portal.skills.updatedAt", { time: day }) : "";
}
