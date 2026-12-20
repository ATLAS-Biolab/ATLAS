import { createApp, h } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ChatSessionItem } from "@/types/session";
import SessionRecencyList from "./SessionRecencyList.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.useRealTimers();
});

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

describe("SessionRecencyList", () => {
  it("renders recency headings without per-item timestamps", () => {
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 17, 14, 36, 0));
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(
          SessionRecencyList,
          {
            sessions: [
              session("web_today", new Date(2026, 8, 17, 12, 28, 0)),
              session("web_yday", new Date(2026, 8, 16, 13, 6, 0)),
              session("web_may", new Date(2026, 4, 3, 9, 0, 0)),
            ],
          },
          {
            default: ({ session: item }: { session: ChatSessionItem }) =>
              h("button", { class: "sess-item" }, item.title),
          },
        ),
    });
    app.mount(root);

    const labels = [...root.querySelectorAll(".session-group-label")].map((el) => el.textContent);
    expect(labels).toEqual(["今天", "昨天", "2026-05"]);
    expect(root.querySelectorAll(".sess-item")).toHaveLength(3);
    expect(root.textContent).not.toMatch(/\d{1,2}:\d{2}/);
  });
});
