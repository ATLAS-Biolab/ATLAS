import { locale, t } from "@/i18n";

// 相对时间格式化：把时间戳/日期串渲染为「刚刚 / N 分钟前 / N 天前」等。
export function timeAgo(input: string | number | Date): string {
  const date = new Date(input);
  const diff = Date.now() - date.getTime();
  if (Number.isNaN(diff)) return "";
  const sec = Math.floor(diff / 1000);
  if (sec < 60) return t("common.time.justNow");
  const min = Math.floor(sec / 60);
  if (min < 60) return t("common.time.minutesAgo", { n: min });
  const hr = Math.floor(min / 60);
  if (hr < 24) return t("common.time.hoursAgo", { n: hr });
  const day = Math.floor(hr / 24);
  if (day < 30) return t("common.time.daysAgo", { n: day });
  const month = Math.floor(day / 30);
  if (month < 12) return t("common.time.monthsAgo", { n: month });
  return t("common.time.yearsAgo", { n: Math.floor(month / 12) });
}

function toDate(input: string | number | Date): Date | null {
  const date = new Date(input);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** 绝对日期时间；locale 由 i18n 单一来源提供，组件不得自行传入语言标签。 */
export function formatDateTime(
  input: string | number | Date,
  options: Intl.DateTimeFormatOptions = {},
): string {
  const date = toDate(input);
  if (!date) return "";
  return date.toLocaleString(locale.value, options);
}

/** 仅年月日，用于卡片等只需精确到日的展示。 */
export function formatDate(
  input: string | number | Date,
  options: Intl.DateTimeFormatOptions = {},
): string {
  const date = toDate(input);
  if (!date) return "";
  return date.toLocaleDateString(locale.value, {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    ...options,
  });
}

/** 仅时分秒（24 小时制），用于日志/会话流水。 */
export function formatTimeOfDay(input: string | number | Date): string {
  const date = toDate(input);
  if (!date) return "";
  return date.toLocaleTimeString(locale.value, { hour12: false });
}

/**
 * 一轮 agent 的耗时，给「已处理 1m 6s」用。
 * 不到 1 秒不显示；整分、整小时不补 0。
 */
export function formatRunDuration(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  if (total <= 0) return "";
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const parts: string[] = [];
  if (hours) parts.push(`${hours}h`);
  if (minutes) parts.push(`${minutes}m`);
  if (seconds || parts.length === 0) parts.push(`${seconds}s`);
  return parts.join(" ");
}

const WEEKDAY_KEYS = [
  "common.time.weekdaySun",
  "common.time.weekdayMon",
  "common.time.weekdayTue",
  "common.time.weekdayWed",
  "common.time.weekdayThu",
  "common.time.weekdayFri",
  "common.time.weekdaySat",
] as const;
const MONTH_KEYS = [
  "common.time.month1",
  "common.time.month2",
  "common.time.month3",
  "common.time.month4",
  "common.time.month5",
  "common.time.month6",
  "common.time.month7",
  "common.time.month8",
  "common.time.month9",
  "common.time.month10",
  "common.time.month11",
  "common.time.month12",
] as const;

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

/** 本地日历日序号，避免夏令时把「隔了几天」算歪。 */
function localDayStamp(date: Date): number {
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
}

/**
 * 一轮结束的钟点。当天 `12:04`，近 6 天 `星期三11:48`，
 * 同年更早 `9月24日 15:15`，跨年再带年份。
 */
export function formatRunClock(input: string | number | Date, now: Date = new Date()): string {
  const date = toDate(input);
  if (!date) return "";
  const time = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
  const days = Math.round((localDayStamp(now) - localDayStamp(date)) / 86_400_000);
  if (days <= 0) return time;
  const weekday = t(WEEKDAY_KEYS[date.getDay()] ?? WEEKDAY_KEYS[0]);
  if (days < 7) return t("common.time.runWeekday", { weekday, time });
  const month = t(MONTH_KEYS[date.getMonth()] ?? MONTH_KEYS[0]);
  const day = date.getDate();
  if (date.getFullYear() === now.getFullYear()) {
    return t("common.time.runDate", { month, day, time });
  }
  return t("common.time.runDateYear", { year: date.getFullYear(), month, day, time });
}

/**
 * 已运行时长计数器（`m:ss` / `h:mm:ss`）。
 * 数字时钟不随语言变化，所以不走 Intl，也不需要双语文案。
 */
export function formatElapsed(seconds: number): string {
  const total = Math.max(0, Math.round(seconds || 0));
  const minutes = Math.floor(total / 60);
  const secondPart = String(total % 60).padStart(2, "0");
  if (minutes < 60) return `${minutes}:${secondPart}`;
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}:${secondPart}`;
}

/** 短日期时间：月/日 + 时:分，用于列表与会话菜单。 */
export function formatShortDateTime(input: string | number | Date): string {
  return formatDateTime(input, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** 会话更新时间：当天只显示时:分，跨天显示月/日 + 时:分。 */
export function formatSessionUpdated(input: string | number | Date): string {
  const date = toDate(input);
  if (!date) return "";
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) {
    return date.toLocaleTimeString(locale.value, {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }
  return formatShortDateTime(input);
}

/** 仅时:分（24 小时制），用于对话目录分组内单条时间列。 */
export function formatClockHHMM(input: string | number | Date | undefined): string {
  if (input === undefined || input === "") return "";
  const date = toDate(input);
  if (!date) return "";
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

/**
 * 折叠分组时间范围摘要：
 * - 同日：`11月21日周六, 19:21 – 23:47`（或单时间 `11月21日周六, 19:21`）
 * - 跨日：`11月20日 19:21 – 11月21日 09:15`
 */
export function formatMessageRangeTime(
  startInput: string | number | Date | undefined,
  endInput: string | number | Date | undefined,
): string {
  const start = startInput !== undefined && startInput !== "" ? toDate(startInput) : null;
  const end = endInput !== undefined && endInput !== "" ? toDate(endInput) : null;
  const first = start ?? end;
  const last = end ?? start;
  if (!first || !last) return "";

  const startClock = `${pad2(first.getHours())}:${pad2(first.getMinutes())}`;
  const endClock = `${pad2(last.getHours())}:${pad2(last.getMinutes())}`;
  const sameDay =
    first.getFullYear() === last.getFullYear() &&
    first.getMonth() === last.getMonth() &&
    first.getDate() === last.getDate();

  if (sameDay) {
    const dayLabel = first.toLocaleDateString(locale.value, {
      month: "short",
      day: "numeric",
      weekday: "short",
    });
    return startClock === endClock
      ? `${dayLabel}, ${startClock}`
      : `${dayLabel}, ${startClock} – ${endClock}`;
  }

  const startDay = first.toLocaleDateString(locale.value, {
    month: "short",
    day: "numeric",
  });
  const endDay = last.toLocaleDateString(locale.value, {
    month: "short",
    day: "numeric",
  });
  return `${startDay} ${startClock} – ${endDay} ${endClock}`;
}
