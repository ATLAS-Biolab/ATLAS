/** 通知展示、路由解析、日期分组与类型图标（结构化 i18n 单一真相源）。 */

import { t } from "@/i18n";
import { formatClockHHMM, formatDate } from "@/lib/formatTime";
import type { NotificationItem } from "@/stores/notifications";

export type NotificationGlyph = "info" | "warning" | "critical" | "invite" | "success";

export interface NotificationDayGroup<T> {
  key: string;
  label: string;
  items: T[];
}

export function isSafeImageUrl(raw?: string | null): boolean {
  if (!raw) return false;
  const value = raw.trim();
  if (!value || value.includes("\\")) return false;
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code < 32 || code === 127) return false;
  }
  if (value.startsWith("/")) return !value.startsWith("//");
  if (!/^https?:\/\//i.test(value)) return false;
  try {
    const url = new URL(value);
    return (url.protocol === "http:" || url.protocol === "https:") && Boolean(url.host);
  } catch {
    return false;
  }
}

function strField(data: Record<string, unknown>, key: string): string {
  const val = data[key];
  return typeof val === "string" ? val : "";
}

export function notificationTitle(item: NotificationItem): string {
  if (item.kind === "announcement") return item.title;
  const data = item.data || {};
  switch (item.event_type) {
    case "project.join_requested":
      return t("notification.events.joinRequested.title");
    case "project.member_joined":
      return t("notification.events.memberJoined.title");
    case "project.join_decided":
      return data.approved
        ? t("notification.events.joinApproved.title")
        : t("notification.events.joinRejected.title");
    case "project.owner_transferred":
      return t("notification.events.ownerTransferred.title");
    case "project.member_removed":
      return t("notification.events.memberRemoved.title");
    case "project.deleted":
      return t("notification.events.projectDeleted.title");
    default:
      return strField(data, "title") || item.event_type;
  }
}

export function notificationBody(item: NotificationItem): string {
  if (item.kind === "announcement") return item.content;
  const data = item.data || {};
  const actor = strField(data, "actor_name") || strField(data, "actor_id");
  const project = strField(data, "project_name") || strField(data, "project_id");
  switch (item.event_type) {
    case "project.join_requested":
      if (actor && project) {
        return t("notification.events.joinRequested.body", { actor, project });
      }
      return strField(data, "content");
    case "project.member_joined":
      if (actor && project) {
        return t("notification.events.memberJoined.body", { actor, project });
      }
      return strField(data, "content");
    case "project.join_decided":
      if (project) {
        return data.approved
          ? t("notification.events.joinApproved.body", { project })
          : t("notification.events.joinRejected.body", { project });
      }
      return strField(data, "content");
    case "project.owner_transferred":
      return project
        ? t("notification.events.ownerTransferred.body", { project })
        : strField(data, "content");
    case "project.member_removed":
      return project
        ? t("notification.events.memberRemoved.body", { project })
        : strField(data, "content");
    case "project.deleted":
      return project
        ? t("notification.events.projectDeleted.body", { project })
        : strField(data, "content");
    default:
      return strField(data, "content");
  }
}

/** 列表两行摘要：剥离常见 Markdown 符号，保持清爽可读。 */
export function notificationSummary(item: NotificationItem): string {
  const raw = notificationBody(item);
  if (item.kind !== "announcement") return raw;
  return raw
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[`*_~#>]+/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/** 业务通知不落 link_url，由前端按 event_type 与 data 实时解析目标路由。 */
export function resolveNotificationRoute(item: NotificationItem): string | null {
  if (item.kind === "announcement") return null;
  const data = item.data || {};
  const projectId = strField(data, "project_id").trim();
  if (!projectId) return null;
  const projectRoute = `/agent?project=${encodeURIComponent(projectId)}`;
  switch (item.event_type) {
    case "project.join_requested":
    case "project.member_joined":
    case "project.owner_transferred":
      return projectRoute;
    case "project.join_decided":
      return data.approved ? projectRoute : null;
    case "project.member_removed":
    case "project.deleted":
    default:
      return null;
  }
}

export function notificationInstant(item: { created_at?: string | null }): Date | null {
  if (!item.created_at) return null;
  const date = new Date(item.created_at);
  return Number.isNaN(date.getTime()) ? null : date;
}

export const notificationClock = formatClockHHMM;

export function notificationDayLabel(date: Date, now = new Date()): string {
  const sameYear = date.getFullYear() === now.getFullYear();
  return formatDate(date, {
    ...(sameYear ? { year: undefined } : {}),
    month: "long",
    day: "numeric",
  });
}

export function groupNotificationsByDay<T extends { created_at?: string | null }>(
  items: T[],
  now = new Date(),
): NotificationDayGroup<T>[] {
  const groups: NotificationDayGroup<T>[] = [];
  const index = new Map<string, NotificationDayGroup<T>>();
  for (const item of items) {
    const date = notificationInstant(item);
    const key = date
      ? `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`
      : "undated";
    let group = index.get(key);
    if (!group) {
      group = {
        key,
        label: date ? notificationDayLabel(date, now) : "",
        items: [],
      };
      index.set(key, group);
      groups.push(group);
    }
    group.items.push(item);
  }
  return groups;
}

export function notificationGlyph(item: NotificationItem): NotificationGlyph {
  if (item.kind === "inbox") {
    switch (item.event_type) {
      case "project.join_requested":
      case "project.member_joined":
        return "invite";
      case "project.join_decided":
        return item.data?.approved ? "success" : "warning";
      case "project.member_removed":
      case "project.deleted":
        return "warning";
      default:
        return "info";
    }
  }
  if (item.category === "incident") return "critical";
  if (item.category === "maintenance") return "warning";
  if (item.category === "bugfix" || item.category === "feature_update") return "success";
  return "info";
}
