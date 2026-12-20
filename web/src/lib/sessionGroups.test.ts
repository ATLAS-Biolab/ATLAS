import { describe, expect, it } from "vitest";
import type { ChatSessionItem } from "@/types/session";
import { groupSessionsByRecency, sessionRecencyBucket, sessionYearMonth } from "./sessionGroups";

function session(id: string, updated: Date): ChatSessionItem {
  const iso = updated.toISOString();
  return {
    id,
    user_id: "u",
    project_id: null,
    title: id,
    is_active: true,
    created_at: iso,
    updated_at: iso,
  };
}

describe("sessionRecencyBucket", () => {
  const now = new Date(2026, 8, 17, 14, 36, 0);

  it("splits today / yesterday / last 7 / last 30 / month", () => {
    expect(sessionRecencyBucket(new Date(2026, 8, 17, 12, 28, 0), now).kind).toBe("today");
    expect(sessionRecencyBucket(new Date(2026, 8, 16, 13, 6, 0), now).kind).toBe("yesterday");
    expect(sessionRecencyBucket(new Date(2026, 8, 14, 14, 29, 0), now).kind).toBe("last7");
    expect(sessionRecencyBucket(new Date(2026, 8, 11, 0, 0, 0), now).kind).toBe("last7");
    expect(sessionRecencyBucket(new Date(2026, 8, 10, 23, 59, 0), now).kind).toBe("last7");
    expect(sessionRecencyBucket(new Date(2026, 8, 9, 18, 7, 0), now).kind).toBe("last30");
    expect(sessionRecencyBucket(new Date(2026, 7, 18, 8, 0, 0), now).kind).toBe("last30");
    expect(sessionRecencyBucket(new Date(2026, 4, 3, 9, 0, 0), now)).toEqual({
      kind: "month",
      yearMonth: "2026-05",
    });
  });

  it("treats invalid timestamps as today", () => {
    expect(sessionRecencyBucket("not-a-date", now).kind).toBe("today");
  });
});

describe("groupSessionsByRecency", () => {
  const now = new Date(2026, 8, 17, 14, 36, 0);

  it("keeps newest-first order and skips empty buckets", () => {
    const items = [
      session("web_today", new Date(2026, 8, 17, 12, 28, 0)),
      session("web_yday", new Date(2026, 8, 16, 13, 6, 0)),
      session("web_week", new Date(2026, 8, 14, 14, 29, 0)),
      session("web_month", new Date(2026, 8, 1, 17, 51, 0)),
      session("web_may_new", new Date(2026, 4, 20, 10, 0, 0)),
      session("web_may_old", new Date(2026, 4, 3, 9, 0, 0)),
      session("web_april", new Date(2026, 3, 12, 8, 0, 0)),
    ];
    const groups = groupSessionsByRecency(items, now);
    expect(groups.map((group) => [group.id, group.sessions.map((item) => item.id)])).toEqual([
      ["today", ["web_today"]],
      ["yesterday", ["web_yday"]],
      ["last7", ["web_week"]],
      ["last30", ["web_month"]],
      ["month:2026-05", ["web_may_new", "web_may_old"]],
      ["month:2026-04", ["web_april"]],
    ]);
  });

  it("formats month keys as YYYY-MM", () => {
    expect(sessionYearMonth(new Date(2026, 4, 3))).toBe("2026-05");
  });
});
