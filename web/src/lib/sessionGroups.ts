import type { ChatSessionItem } from "@/types/session";

export type SessionRecencyKind = "today" | "yesterday" | "last7" | "last30" | "month";

export type SessionRecencyBucket = {
  kind: SessionRecencyKind;
  yearMonth?: string;
};

export type SessionRecencyGroup<T extends ChatSessionItem = ChatSessionItem> = {
  id: string;
  kind: SessionRecencyKind;
  yearMonth?: string;
  sessions: T[];
};

function startOfLocalDay(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

function addLocalDays(date: Date, days: number): Date {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days);
}

function toDate(input: string | number | Date): Date | null {
  const date = input instanceof Date ? input : new Date(input);
  return Number.isFinite(date.getTime()) ? date : null;
}

export function sessionYearMonth(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  return `${date.getFullYear()}-${month}`;
}

/** 按本地日历切分：今天 / 昨天 / 近 7 天 / 近 30 天 / YYYY-MM。 */
export function sessionRecencyBucket(
  updatedAt: string | number | Date,
  now = new Date(),
): SessionRecencyBucket {
  const date = toDate(updatedAt);
  if (!date) return { kind: "today" };

  const todayStart = startOfLocalDay(now);
  const yesterdayStart = addLocalDays(todayStart, -1);
  const last7Start = addLocalDays(todayStart, -7);
  const last30Start = addLocalDays(todayStart, -30);
  const ts = date.getTime();

  if (ts >= todayStart.getTime()) return { kind: "today" };
  if (ts >= yesterdayStart.getTime()) return { kind: "yesterday" };
  if (ts >= last7Start.getTime()) return { kind: "last7" };
  if (ts >= last30Start.getTime()) return { kind: "last30" };
  return { kind: "month", yearMonth: sessionYearMonth(date) };
}

export function recencyGroupId(bucket: SessionRecencyBucket): string {
  return bucket.kind === "month" ? `month:${bucket.yearMonth || ""}` : bucket.kind;
}

const NAMED_ORDER: SessionRecencyKind[] = ["today", "yesterday", "last7", "last30"];

export function groupSessionsByRecency<T extends ChatSessionItem>(
  sessions: T[],
  now = new Date(),
): SessionRecencyGroup<T>[] {
  const groups = new Map<string, SessionRecencyGroup<T>>();
  for (const session of sessions) {
    const bucket = sessionRecencyBucket(session.updated_at, now);
    const id = recencyGroupId(bucket);
    let group = groups.get(id);
    if (!group) {
      group = { id, kind: bucket.kind, yearMonth: bucket.yearMonth, sessions: [] };
      groups.set(id, group);
    }
    group.sessions.push(session);
  }

  const named = NAMED_ORDER.flatMap((kind) => {
    const group = groups.get(kind);
    return group ? [group] : [];
  });
  const months = [...groups.values()]
    .filter((group) => group.kind === "month")
    .sort((a, b) => {
      const left = a.yearMonth || "";
      const right = b.yearMonth || "";
      if (left === right) return 0;
      return left < right ? 1 : -1;
    });
  return [...named, ...months];
}
