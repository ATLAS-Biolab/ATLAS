import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useChatStore } from "@/stores/chat";
import type { ReplaceTurnPreviewData } from "@/lib/sessionCommands";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
let pinia: ReturnType<typeof createPinia> | null = null;

function flushPromises(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function makeMsg(id: string, message_type: string, display_content: string): DisplayMessage {
  return {
    id,
    session_id: "web_012345abcdef",
    message_type,
    display_content,
  };
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async () => new Response(JSON.stringify([]))),
  );
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  pinia = null;
  vi.unstubAllGlobals();
});

async function mountPanel(extra: Record<string, unknown> = {}) {
  pinia = createPinia();
  setActivePinia(pinia);
  root = document.createElement("div");
  document.body.appendChild(root);
  const messages = [
    makeMsg("msg_opt_client_a", "user_input", "Original A"),
    makeMsg("msg_ans_a", "assistant_response", "Answer A"),
  ];
  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: "",
        messages,
        pendingPermission: null,
        sessionId: "web_012345abcdef",
        ...extra,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return { el: root, chat: useChatStore(pinia) };
}

function clickConfirmDialog() {
  const confirmBtn = document.body.querySelector(
    '[role="alertdialog"] .atlas-alert-btn--primary, [role="alertdialog"] .atlas-alert-btn--danger',
  ) as HTMLButtonElement | null;
  expect(confirmBtn).not.toBeNull();
  confirmBtn!.click();
}

describe("ChatPanel replace-turn preview & 409 conflict flow (P0-3)", () => {
  it("previews canonical target/version on submit, prompts confirmation, and submits with pinned preview", async () => {
    const previewData: ReplaceTurnPreviewData = {
      target_message_id: "msg_actual_a",
      history_revision: 42,
      turn_generation: 1,
      has_active_tasks: true,
      active_query: false,
      active_jobs: [{ job_id: "job_1", kind: "hpc" }],
    };
    const previewReplaceTurn = vi.fn().mockResolvedValue(previewData);
    const onReplaceTurn = vi.fn();

    const { el } = await mountPanel({ previewReplaceTurn, onReplaceTurn });
    const editBtn = el.querySelector('button[aria-label="编辑消息"]') as HTMLButtonElement;
    expect(editBtn).not.toBeNull();
    editBtn.click();
    await flushPromises();
    await nextTick();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.value = "Edited A";
    textarea.dispatchEvent(new Event("input"));
    await nextTick();

    const sendBtn = el.querySelector(".turn-editor-bar .atlas-btn-primary") as HTMLButtonElement;
    sendBtn.click();
    await flushPromises();
    await nextTick();

    expect(previewReplaceTurn).toHaveBeenCalledWith("msg_opt_client_a");
    expect(el.querySelector('[data-testid="turn-editor-active-hint"]')).not.toBeNull();
    expect(document.body.querySelector('[role="alertdialog"] .atlas-alert-btn--danger')).not.toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();

    clickConfirmDialog();
    await flushPromises();
    await nextTick();

    expect(onReplaceTurn).toHaveBeenCalledWith("msg_actual_a", "Edited A", previewData);
  });

  it("refreshes version pin on 409 source_changed when same target is still latest", async () => {
    const firstPreview: ReplaceTurnPreviewData = {
      target_message_id: "msg_actual_a",
      history_revision: 10,
      turn_generation: 1,
      has_active_tasks: false,
      active_query: false,
      active_jobs: [],
    };
    const refreshedPreview: ReplaceTurnPreviewData = {
      ...firstPreview,
      history_revision: 11,
    };
    const previewReplaceTurn = vi
      .fn()
      .mockResolvedValueOnce(firstPreview)
      .mockResolvedValueOnce(refreshedPreview);
    const onReplaceTurn = vi.fn();

    const { el, chat } = await mountPanel({ previewReplaceTurn, onReplaceTurn });
    (el.querySelector('button[aria-label="编辑消息"]') as HTMLButtonElement).click();
    await flushPromises();
    await nextTick();

    const sendBtn = el.querySelector(".turn-editor-bar .atlas-btn-primary") as HTMLButtonElement;
    chat.beginReplaceTurn();
    sendBtn.click();
    await flushPromises();
    await nextTick();
    clickConfirmDialog();
    await flushPromises();
    await nextTick();

    chat.failReplaceTurn("source_changed");
    await flushPromises();
    await nextTick();

    expect(previewReplaceTurn).toHaveBeenNthCalledWith(2, "msg_actual_a");
    expect(el.querySelector('[data-testid="turn-editor-conflict"]')).not.toBeNull();
    expect(sendBtn.disabled).toBe(false);

    sendBtn.click();
    await flushPromises();
    await nextTick();
    clickConfirmDialog();
    await flushPromises();
    await nextTick();

    expect(onReplaceTurn).toHaveBeenLastCalledWith("msg_actual_a", "Original A", refreshedPreview);
  });

  it("locks submit and preserves draft on 409 source_changed when newer turn B arrived", async () => {
    const firstPreview: ReplaceTurnPreviewData = {
      target_message_id: "msg_actual_a",
      history_revision: 10,
      turn_generation: 1,
      has_active_tasks: false,
      active_query: false,
      active_jobs: [],
    };
    // Preview after B arrived either fails (null) or resolves to B's id (!= msg_actual_a).
    const previewReplaceTurn = vi
      .fn()
      .mockResolvedValueOnce(firstPreview)
      .mockResolvedValueOnce(null);
    const onReplaceTurn = vi.fn();

    const { el, chat } = await mountPanel({ previewReplaceTurn, onReplaceTurn });
    (el.querySelector('button[aria-label="编辑消息"]') as HTMLButtonElement).click();
    await flushPromises();
    await nextTick();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.value = "My unsent draft for A";
    textarea.dispatchEvent(new Event("input"));
    await nextTick();

    const sendBtn = el.querySelector(".turn-editor-bar .atlas-btn-primary") as HTMLButtonElement;
    chat.beginReplaceTurn();
    sendBtn.click();
    await flushPromises();
    await nextTick();
    clickConfirmDialog();
    await flushPromises();
    await nextTick();

    chat.failReplaceTurn("source_changed");
    await flushPromises();
    await nextTick();

    expect(el.querySelector('[data-testid="turn-editor-stale"]')).not.toBeNull();
    expect(sendBtn.disabled).toBe(true);
    expect((el.querySelector(".turn-editor-input") as HTMLTextAreaElement).value).toBe(
      "My unsent draft for A",
    );
  });

  it("blocks submit without silent bypass when preview fails, then requires explicit confirmation on recovery", async () => {
    const recoveredPreview: ReplaceTurnPreviewData = {
      target_message_id: "msg_actual_a",
      history_revision: 15,
      turn_generation: 2,
      has_active_tasks: true,
      active_query: true,
      active_jobs: [],
    };
    const previewReplaceTurn = vi
      .fn()
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(recoveredPreview);
    const onReplaceTurn = vi.fn();

    const { el } = await mountPanel({ previewReplaceTurn, onReplaceTurn });
    (el.querySelector('button[aria-label="编辑消息"]') as HTMLButtonElement).click();
    await flushPromises();
    await nextTick();

    // First submit preview failure surfaces alert, keeps dialog closed, and never submits.
    const sendBtn = el.querySelector(".turn-editor-bar .atlas-btn-primary") as HTMLButtonElement;
    sendBtn.click();
    await flushPromises();
    await nextTick();
    expect(previewReplaceTurn).toHaveBeenCalledTimes(1);
    expect(el.querySelector('[data-testid="turn-editor-preview-failed"]')).not.toBeNull();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();

    // Clicking retry while preview still returns null keeps alert and NEVER emits replace-turn.
    sendBtn.click();
    await flushPromises();
    await nextTick();
    expect(previewReplaceTurn).toHaveBeenCalledTimes(2);
    expect(el.querySelector('[data-testid="turn-editor-preview-failed"]')).not.toBeNull();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();

    // Clicking retry once preview recovers loads version pin and opens danger confirmation dialog.
    sendBtn.click();
    await flushPromises();
    await nextTick();
    expect(previewReplaceTurn).toHaveBeenCalledTimes(3);
    expect(el.querySelector('[data-testid="turn-editor-preview-failed"]')).toBeNull();
    expect(document.body.querySelector('[role="alertdialog"] .atlas-alert-btn--danger')).not.toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();

    // Explicit confirmation emits replace-turn with resolved canonical target and version pin.
    clickConfirmDialog();
    await flushPromises();
    await nextTick();
    expect(onReplaceTurn).toHaveBeenCalledTimes(1);
    expect(onReplaceTurn).toHaveBeenCalledWith("msg_actual_a", "Original A", recoveredPreview);
  });

  it("blocks empty or whitespace-only drafts from submitting", async () => {
    const previewReplaceTurn = vi.fn().mockResolvedValue({
      target_message_id: "msg_actual_a",
      history_revision: 10,
      turn_generation: 1,
      has_active_tasks: false,
      active_query: false,
      active_jobs: [],
    });
    const onReplaceTurn = vi.fn();

    const { el } = await mountPanel({ previewReplaceTurn, onReplaceTurn });
    (el.querySelector('button[aria-label="编辑消息"]') as HTMLButtonElement).click();
    await flushPromises();
    await nextTick();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.value = "   \n  ";
    textarea.dispatchEvent(new Event("input"));
    await nextTick();

    const sendBtn = el.querySelector(".turn-editor-bar .atlas-btn-primary") as HTMLButtonElement;
    expect(sendBtn.disabled).toBe(true);
    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await flushPromises();
    expect(onReplaceTurn).not.toHaveBeenCalled();
  });

  it("reveals user message actions by default only on the latest user turn", async () => {
    const { el } = await mountPanel({
      messages: [
        makeMsg("u1", "user_input", "First question"),
        makeMsg("a1", "assistant_response", "First answer"),
        makeMsg("u2", "user_input", "Latest question"),
        makeMsg("a2", "assistant_response", "Latest answer"),
      ],
    });

    const userActions = Array.from(el.querySelectorAll(".msg-block--user .msg-actions--end"));
    expect(userActions).toHaveLength(2);

    expect(userActions[0].classList.contains("is-revealed")).toBe(false);
    expect(userActions[0].querySelector('button[aria-label="复制消息"]')).not.toBeNull();
    expect(userActions[0].querySelector('button[aria-label="编辑消息"]')).toBeNull();

    expect(userActions[1].classList.contains("is-revealed")).toBe(true);
    const editBtn = userActions[1].querySelector<HTMLButtonElement>('button[aria-label="编辑消息"]');
    expect(userActions[1].querySelector('button[aria-label="复制消息"]')).not.toBeNull();
    expect(editBtn).not.toBeNull();
    // Use AtlasPopover tooltip instead of native delayed title attribute.
    expect(editBtn?.hasAttribute("title")).toBe(false);
    editBtn?.closest(".atlas-popover")?.dispatchEvent(
      new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }),
    );
    await nextTick();
    await nextTick();
    expect(document.body.querySelector('.atlas-popover-panel.is-tooltip[role="tooltip"]')?.textContent?.trim()).toBe(
      "编辑消息",
    );
  });
});
