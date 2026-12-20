import { createPinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import ForkSourceButton from "@/components/ForkSourceButton.vue";
import { reviewSessionKey } from "@/composables/reviewContext";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const source = "msg_123456abcdef";
function message(id: string, message_type: string, data?: Record<string, unknown>): DisplayMessage {
  return { id, session_id: "web_012345abcdef", message_type, display_content: message_type === "assistant_response" ? "Completed answer" : "Question", data };
}
const messages = [message("msg_012345abcdef", "user_input"), message(source, "assistant_response")];
beforeEach(() => vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response(JSON.stringify({ activity: "done" })))));
afterEach(() => { app?.unmount(); root?.remove(); app = null; root = null; vi.unstubAllGlobals(); });

async function mount(extra: Record<string, unknown> = {}) {
  root = document.createElement("div"); document.body.appendChild(root);
  app = createApp({ render: () => h(ChatPanel, { modelValue: "", messages, pendingPermission: null,
    sessionId: "web_012345abcdef", ...extra }) });
  app.use(createPinia()); app.mount(root); await nextTick();
  return root;
}

describe("ChatPanel conversation fork", () => {
  it("emits the final persisted answer id from the branch icon", async () => {
    const fork = vi.fn(); const el = await mount({ onForkSession: fork });
    const button = el.querySelector('[data-testid="fork-session"]') as HTMLButtonElement;
    expect(button).not.toBeNull();
    expect(button.hasAttribute("title")).toBe(false);
    expect(button.getAttribute("aria-label")).toBe("分支到新聊天");
    button.closest(".atlas-popover")?.dispatchEvent(
      new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }),
    );
    await nextTick();
    await nextTick();
    expect(document.body.querySelector('.atlas-popover-panel.is-tooltip[role="tooltip"]')?.textContent?.trim()).toBe("分支到新聊天");
    expect(button.querySelector("use")?.getAttribute("href")).toBe("#i-fork");
    button.click();
    expect(fork).toHaveBeenCalledWith(source);
  });

  it.each([{ readonly: true }, { composerEnabled: false }, { querying: true }])(
    "does not expose fork to a readonly/busy conversation: %j", async (props) => {
      const el = await mount(props); expect(el.querySelector('[data-testid="fork-session"]')).toBeNull();
    },
  );

  it("renders inherited forms and follow-ups without active controls", async () => {
    const inherited = { fork_source_message_id: "msg_ffffffffffff" };
    const el = await mount({ messages: [messages[0], message("tool", "tool_result", {
      ...inherited, ui: { kind: "feedback.quick_pick", payload: { prompt: "Historical question", options: ["Old approval"] } },
    }), message(source, "assistant_response", { ...inherited, continue_rail: { kind: "continue", items: ["Old action", "Other action"] } })] });
    expect(el.textContent).toContain("Historical question");
    expect(el.querySelector(".feedback-actions")).toBeNull();
    expect(el.querySelector(".continue-rail")).toBeNull();
  });

  it("does not repeat a prompt the user already answered", async () => {
    const inherited = { fork_source_message_id: "msg_ffffffffffff" };
    const reply: DisplayMessage = {
      id: "msg_cancel012345",
      session_id: "web_012345abcdef",
      message_type: "user_input",
      display_content: "取消",
      data: { ...inherited, input_origin: "ui" },
    };
    const el = await mount({ messages: [messages[0], message("tool", "tool_result", {
      ...inherited,
      ui: { kind: "feedback.form", payload: { prompt: "专利库检索目前被这些站点挡住了", questions: [] } },
    }), reply, message(source, "assistant_response", inherited)] });
    expect(el.textContent).not.toContain("专利库检索目前被这些站点挡住了");
    expect(el.textContent).toContain("取消");
    expect(el.querySelector(".feedback-actions")).toBeNull();
  });

  it("does not repeat the source note inside the transcript", async () => {
    const el = await mount({ forkOrigin: { source_session_id: "web_abcdef012345", source_message_id: source, source_message_index: 1 }, forkSourceUnavailable: true });
    expect(el.querySelector('[data-testid="fork-origin"]')).toBeNull();
    expect(el.textContent).not.toContain("原聊天不可用");
    expect(el.textContent).not.toContain("继续使用本项目工作区");
    expect(el.textContent).toContain("Completed answer");
  });

  it("offers review only on the latest completed answer", async () => {
    const earlier = message("msg_aaaaaaabcdef", "assistant_response");
    earlier.display_content = "Earlier answer";
    const latest = message("msg_ccccccabcdef", "assistant_response");
    latest.display_content = "Latest answer";
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(ChatPanel, {
        modelValue: "",
        messages: [
          message("msg_111111abcdef", "user_input"),
          earlier,
          message("msg_222222abcdef", "user_input"),
          latest,
        ],
        pendingPermission: null,
        sessionId: "web_012345abcdef",
      }),
    });
    app.use(createPinia());
    app.provide(reviewSessionKey, {
      querying: ref(false),
      viewFor: () => null,
      startReview: vi.fn(),
      cancelReviewQuery: vi.fn(),
    } as never);
    app.mount(root);
    await nextTick();
    const reviews = [...root.querySelectorAll("[data-testid='review-session']")];
    expect(reviews).toHaveLength(1);
    expect(reviews[0]?.textContent?.trim()).toBe("");
    expect(reviews[0]?.hasAttribute("title")).toBe(false);
    expect(reviews[0]?.getAttribute("aria-label")).toBe("审查此次任务");
    reviews[0]?.closest(".atlas-popover")?.dispatchEvent(
      new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }),
    );
    await nextTick();
    await nextTick();
    expect(document.body.querySelector('.atlas-popover-panel.is-tooltip[role="tooltip"]')?.textContent?.trim()).toBe("审查此次任务");
    (reviews[0] as HTMLButtonElement).click();
    await nextTick();
    expect(document.body.querySelector('.atlas-popover-panel.is-tooltip[role="tooltip"]')).toBeNull();
    expect(reviews[0]?.closest("[data-turn-id]")?.textContent).toContain("Latest answer");
    expect(root.querySelectorAll("[data-testid='fork-session']")).toHaveLength(2);
  });

  it("hides review once the latest answer already has a finished review", async () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(ChatPanel, {
        modelValue: "",
        messages,
        pendingPermission: null,
        sessionId: "web_012345abcdef",
      }),
    });
    app.use(createPinia());
    app.provide(reviewSessionKey, {
      querying: ref(false),
      viewFor: (id: string) => id === source
        ? { querying: false, hint: "", error: "", body: "未发现影响结论的问题。", suggestions: [] }
        : null,
      startReview: vi.fn(),
      cancelReviewQuery: vi.fn(),
    } as never);
    app.mount(root);
    await nextTick();
    expect(root.querySelector("[data-testid='review-session']")).toBeNull();
    expect(root.querySelector("[data-testid='review-inline']")).toBeTruthy();
    expect(root.querySelector("[data-testid='fork-session']")).toBeTruthy();
  });

  it("still offers fork on an earlier answer while a later card is unanswered", async () => {
    const form = message("msg_abcdef012345", "tool_result", {
      ui: { kind: "feedback.form", payload: { prompt: "请先确认几点", questions: [] } },
    });
    const el = await mount({
      messages: [...messages, message("msg_234567abcdef", "user_input"), form],
    });
    expect(el.querySelectorAll('[data-testid="fork-session"]')).toHaveLength(1);
    expect(el.textContent).toContain("请先确认几点");
  });
});

const origin = { source_session_id: "web_abcdef012345", source_message_id: source, source_message_index: 1 };

describe("fork source label", () => {
  async function mountLabel(extra: Record<string, unknown> = {}) {
    const open = vi.fn();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({ render: () => h(ForkSourceButton, { origin, onOpen: open, ...extra }) });
    app.mount(root);
    await nextTick();
    return { open, el: root };
  }

  it("is underlined text, not a session button", async () => {
    const { open, el } = await mountLabel();
    const link = el.querySelector('[data-testid="fork-origin"]') as HTMLElement;
    expect(link.tagName).toBe("SPAN");
    expect(link.textContent).toBe("原会话");
    expect(link.getAttribute("role")).toBe("link");
    expect(link.classList.contains("new-sess-btn")).toBe(false);
    expect(link.classList.contains("atlas-btn")).toBe(false);
    expect(link.style.textDecoration).toContain("underline");
    link.click();
    expect(open).toHaveBeenCalledOnce();
  });

  it("shows plain text when the original chat is gone", async () => {
    const { open, el } = await mountLabel({ unavailable: true });
    const link = el.querySelector('[data-testid="fork-origin"]') as HTMLElement;
    expect(link.tagName).toBe("SPAN");
    expect(link.textContent).toBe("原聊天不可用");
    expect(link.getAttribute("role")).toBeNull();
    expect(link.style.textDecoration).not.toContain("underline");
    link.click();
    expect(open).not.toHaveBeenCalled();
  });
});
