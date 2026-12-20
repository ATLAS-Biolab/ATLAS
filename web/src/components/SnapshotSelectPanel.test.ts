import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SnapshotSelectPanel from "@/components/SnapshotSelectPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { SnapshotMessage, SnapshotTurn } from "@/types/snapshot";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().setSession("auth_test", "tester");
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

function msg(id: string, type: SnapshotMessage["message_type"], text = ""): SnapshotMessage {
  return {
    id,
    message_type: type,
    display_content: text,
    is_error: false,
    tool_name: type === "tool_call" ? "bash" : null,
    created_at: null,
    data: {},
  };
}

const TURNS: SnapshotTurn[] = [
  { id: "u1", role: "user", selectable: true, messages: [msg("u1", "user_input", "Q1")] },
  { id: "a1", role: "agent", selectable: true, messages: [msg("a1", "assistant_response", "A1")] },
  { id: "u2", role: "user", selectable: true, messages: [msg("u2", "user_input", "Q2")] },
  { id: "t2", role: "agent", selectable: false, messages: [msg("t2", "tool_call")] },
  { id: "u3", role: "user", selectable: true, messages: [msg("u3", "user_input", "Q3")] },
  { id: "a3", role: "agent", selectable: true, messages: [msg("a3", "assistant_response", "A3")] },
];

async function flush() {
  for (let i = 0; i < 4; i += 1) {
    await Promise.resolve();
    await nextTick();
  }
}

async function mountPanel(): Promise<HTMLElement> {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(SnapshotSelectPanel, { sessionId: "web_1" }) });
  app.use(createPinia());
  app.mount(root);
  await flush();
  return root;
}

function checks(el: HTMLElement): HTMLInputElement[] {
  return [...el.querySelectorAll<HTMLInputElement>(".turn-check")];
}

describe("SnapshotSelectPanel", () => {
  it("ticks every message, questions included, but never a reply with no answer", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () => ({ ok: true, status: 200, json: async () => ({ turns: TURNS }) }) as Response,
    );
    const el = await mountPanel();

    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls).toContain("/api/snapshots/preview?session_id=web_1");
    expect(checks(el).map((box) => [box.checked, box.disabled])).toEqual([
      [true, false],
      [true, false],
      [true, false],
      [false, true],
      [true, false],
      [true, false],
    ]);

    (el.querySelector('.turn[data-turn-id="agent-t2"]') as HTMLElement).click();
    (el.querySelector('.turn[data-message-id="u1"]') as HTMLElement).click();
    (el.querySelector('.turn[data-turn-id="agent-a3"]') as HTMLElement).click();
    await nextTick();
    expect(checks(el).map((box) => box.checked)).toEqual([false, true, true, false, true, false]);
    expect(el.querySelector(".snap-select-count")?.textContent).toContain("3");

    el.querySelector<HTMLInputElement>(".snap-select-all input")!.click();
    await nextTick();
    expect(checks(el).map((box) => box.checked)).toEqual([true, true, true, false, true, true]);
  });

  it("surfaces workspace files referenced in ticked turns as opt-in suggestions in the create dialog", async () => {
    const turnsWithRef: SnapshotTurn[] = [
      {
        id: "u1",
        role: "user",
        selectable: true,
        messages: [
          {
            ...msg("u1", "user_input", "Analyse this"),
            data: {
              composer_mentions: [
                { kind: "workspace_path", id: "/workspace/data-1.csv", label: "data-1.csv" },
              ],
            },
          },
        ],
      },
      { id: "a1", role: "agent", selectable: true, messages: [msg("a1", "assistant_response", "Done")] },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () => ({ ok: true, status: 200, json: async () => ({ turns: turnsWithRef }) }) as Response,
    );

    const el = await mountPanel();
    expect(el.querySelector(".ububble .inline-ref-chip")?.textContent).toContain("@data-1.csv");

    const createBtn = el.querySelector<HTMLButtonElement>(".snap-select-actions .atlas-alert-btn--primary")!;
    createBtn.click();
    await flush();

    // BaseDialog teleports to body.
    const pill = document.body.querySelector<HTMLButtonElement>(".snap-suggestion-pill");
    expect(pill).not.toBeNull();
    expect(pill?.textContent).toContain("data-1.csv");

    // Opt-in: nothing added until clicked.
    expect(document.body.querySelectorAll(".snap-files li")).toHaveLength(0);
    pill!.click();
    await flush();
    expect(document.body.querySelectorAll(".snap-files li")).toHaveLength(1);
    expect(document.body.querySelector(".snap-files .snap-file-name")?.textContent).toBe("data-1.csv");
    expect(document.body.querySelector(".snap-suggestion-pill")).toBeNull();
  });
});
