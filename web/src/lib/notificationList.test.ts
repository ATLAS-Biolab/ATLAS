import { describe, expect, it } from "vitest";
import {
  groupNotificationsByDay,
  isSafeImageUrl,
  notificationClock,
  notificationDayLabel,
  notificationGlyph,
  notificationSummary,
  resolveNotificationRoute,
} from "@/lib/notificationList";
import type { AnnouncementItem, InboxNotificationItem } from "@/stores/notifications";

function at(year: number, month: number, day: number, hour: number, minute: number) {
  return new Date(year, month - 1, day, hour, minute).toISOString();
}

const ann = (overrides: Partial<AnnouncementItem> = {}): AnnouncementItem => ({
  id: "ann_1",
  kind: "announcement",
  event_type: "announcement",
  title: "T",
  content: "**Bold** and [link](https://example.com)",
  category: "announcement",
  created_at: at(2026, 10, 11, 8, 7),
  ...overrides,
});

const inbox = (overrides: Partial<InboxNotificationItem> = {}): InboxNotificationItem => ({
  id: "inb_1",
  kind: "inbox",
  event_type: "project.join_requested",
  data: { project_id: "p1", project_name: "Alpha", actor_name: "Bob" },
  created_at: at(2026, 10, 11, 9, 0),
  ...overrides,
});

describe("notificationList", () => {
  it("按日期分组并格式化钟点", () => {
    const groups = groupNotificationsByDay(
      [
        ann({ id: "a", created_at: at(2026, 10, 11, 18, 2) }),
        ann({ id: "b", created_at: at(2026, 10, 11, 8, 7) }),
        ann({ id: "c", created_at: at(2026, 10, 10, 9, 30) }),
      ],
      new Date(2026, 10, 12),
    );
    expect(groups.map((g) => g.items.map((i) => i.id))).toEqual([["a", "b"], ["c"]]);
    expect(notificationClock(new Date(2026, 9, 11, 8, 7))).toBe("08:07");
    expect(notificationDayLabel(new Date(2025, 0, 1), new Date(2026, 0, 1))).toContain("2025");
  });

  it("按事件类型给出准确图标（不再依赖死 invite 字符串）", () => {
    expect(notificationGlyph(inbox({ event_type: "project.join_requested" }))).toBe("invite");
    expect(notificationGlyph(inbox({ event_type: "project.member_joined" }))).toBe("invite");
    expect(notificationGlyph(inbox({ event_type: "project.join_decided", data: { approved: true } }))).toBe("success");
    expect(notificationGlyph(inbox({ event_type: "project.join_decided", data: { approved: false } }))).toBe("warning");
    expect(notificationGlyph(inbox({ event_type: "project.deleted" }))).toBe("warning");
    expect(notificationGlyph(ann({ category: "incident" }))).toBe("critical");
    expect(notificationGlyph(ann({ category: "maintenance" }))).toBe("warning");
    expect(notificationGlyph(ann({ category: "feature_update" }))).toBe("success");
  });

  it("校验安全配图地址并按结构化 data 解析业务路由", () => {
    expect(isSafeImageUrl("https://example.com/a.webp")).toBe(true);
    expect(isSafeImageUrl("/api/notifications/images/notifications/a.webp")).toBe(true);
    expect(isSafeImageUrl("//evil.com/a.webp")).toBe(false);
    expect(isSafeImageUrl("javascript:alert(1)")).toBe(false);

    expect(resolveNotificationRoute(inbox({ event_type: "project.member_joined" }))).toBe("/agent?project=p1");
    expect(resolveNotificationRoute(inbox({ event_type: "project.join_decided", data: { project_id: "p1", approved: false } }))).toBeNull();
    expect(resolveNotificationRoute(inbox({ event_type: "project.deleted" }))).toBeNull();
    expect(resolveNotificationRoute(ann())).toBeNull();
  });

  it("剥离列表摘要中的 Markdown 符号", () => {
    expect(notificationSummary(ann())).toBe("Bold and link");
  });
});
