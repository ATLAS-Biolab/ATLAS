import { createPinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import { formatRunClock } from "@/lib/formatTime";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

function message(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "web_turntime", display_content: "", ...partial } as DisplayMessage;
}

async function mount(
  messages: DisplayMessage[],
  extraProps: Record<string, unknown> = {},
): Promise<HTMLElement> {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(ChatPanel, {
        hideHead: true,
        modelValue: "",
        messages,
        pendingPermission: null,
        composerEnabled: false,
        ...extraProps,
      }),
  });
  app.use(createPinia());
  app.mount(root);
  await nextTick();
  return root;
}

describe("ChatPanel turn timing", () => {
  it("shows the run duration on the fold and the finish time under the reply", async () => {
    const finished = new Date(2026, 8, 24, 15, 15, 0);
    const started = new Date(finished.getTime() - 66_000);
    const el = await mount([
      message({
        id: "u1",
        message_type: "user_input",
        display_content: "查一下这篇",
        created_at: started.toISOString(),
      }),
      message({
        id: "a1",
        message_type: "assistant_response",
        display_content: "先检索来源。",
        created_at: new Date(started.getTime() + 1_000).toISOString(),
      }),
      message({
        id: "t1",
        message_type: "tool_result",
        tool_name: "web_search",
        display_content: "3 hits",
        created_at: new Date(started.getTime() + 30_000).toISOString(),
      }),
      message({
        id: "a2",
        message_type: "assistant_response",
        display_content: "结论在这里。",
        created_at: finished.toISOString(),
      }),
    ]);

    expect(el.querySelector(".process-label")?.textContent).toBe("已处理 1m 6s");
    expect(el.querySelector(".process-duration")?.textContent).toBe("1m 6s");
    expect(el.querySelector(".turn-sep")).toBeNull();
    expect(el.textContent).not.toContain("步");
    (el.querySelector(".process-sum") as HTMLButtonElement).click();
    await nextTick();
    expect(el.querySelector(".process-narration")?.textContent).toContain("先检索来源。");
    const clock = el.querySelector(".msg-run-time");
    expect(clock?.textContent).toBe(formatRunClock(finished));
    expect(clock?.getAttribute("datetime")).toBe(finished.toISOString());
    expect(el.querySelector(".process-narration")?.textContent).toContain("先检索来源。");
    expect(el.textContent).toContain("结论在这里。");
  });

  it("omits the duration span and trailing whitespace when no duration is available", async () => {
    const el = await mount([
      message({ id: "u1", message_type: "user_input", display_content: "查一下" }),
      message({ id: "t1", message_type: "tool_result", tool_name: "web_search", display_content: "ok" }),
      message({ id: "a1", message_type: "assistant_response", display_content: "好了。" }),
    ]);

    expect(el.querySelector(".process-label")?.textContent).toBe("已处理");
    expect(el.querySelector(".process-duration")).toBeNull();
  });

  it("never injects a newer turn's live reasoning into earlier completed turns", async () => {
    const t0 = new Date(2026, 8, 24, 15, 0, 0);
    const el = await mount(
      [
        message({
          id: "u1",
          message_type: "user_input",
          display_content: "你好",
          created_at: t0.toISOString(),
        }),
        message({
          id: "a1",
          message_type: "assistant_response",
          display_content: "你好，有什么可以帮你？",
          created_at: new Date(t0.getTime() + 1_000).toISOString(),
        }),
        message({
          id: "u2",
          message_type: "user_input",
          display_content: "继续",
          created_at: new Date(t0.getTime() + 5_000).toISOString(),
        }),
      ],
      {
        querying: true,
        streamingReasoning: "正在思考第二轮...",
        streamingReasoningDone: false,
      },
    );

    expect(el.querySelectorAll(".process-fold")).toHaveLength(0);
    expect(el.textContent).toContain("正在思考第二轮...");
  });

  it("never resurrects an unresolved ephemeral tool_call in a non-live earlier turn while querying", async () => {
    const t0 = new Date(2026, 8, 24, 15, 0, 0);
    const el = await mount(
      [
        message({
          id: "ephem_orphan",
          message_type: "tool_call",
          display_style: "tool_call",
          tool_name: "bash",
          tool_call_id: "call_orphan",
          display_content: "sleep 60",
          message_index: -1,
          created_at: t0.toISOString(),
        }),
        message({
          id: "u1",
          message_type: "user_input",
          display_content: "请用 bash 执行",
          created_at: new Date(t0.getTime() + 1_000).toISOString(),
        }),
      ],
      {
        querying: true,
      },
    );

    expect(el.querySelectorAll(".process-fold")).toHaveLength(0);
  });
});
