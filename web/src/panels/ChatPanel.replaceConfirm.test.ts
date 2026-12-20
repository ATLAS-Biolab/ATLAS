import { createPinia } from "pinia";
import { createApp, h, nextTick, reactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import { __resetLocaleForTests, t } from "@/i18n";
import type { ReplaceTurnPreviewData } from "@/lib/sessionCommands";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function makePreview(
  has_active_tasks: boolean,
  target_message_id = "msg_012345abcdef",
): ReplaceTurnPreviewData {
  return {
    target_message_id,
    history_revision: 2,
    turn_generation: 1,
    has_active_tasks,
    active_query: has_active_tasks,
    active_jobs: [],
  };
}

function message(id: string, message_type: string, display_content: string): DisplayMessage {
  return { id, session_id: "web_012345abcdef", message_type, display_content };
}

function defaultMessages(): DisplayMessage[] {
  return [
    message("msg_012345abcdef", "user_input", "当前运行进度"),
    message("msg_123456abcdef", "assistant_response", "已完成 99 例"),
  ];
}

beforeEach(() => {
  __resetLocaleForTests();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async () => new Response(JSON.stringify({ activity: "done" }))),
  );
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

async function flush() {
  await Promise.resolve();
  await nextTick();
  await Promise.resolve();
  await nextTick();
}

async function mount(extra: Record<string, unknown> = {}) {
  const state = reactive<Record<string, unknown>>({
    modelValue: "",
    messages: defaultMessages(),
    pendingPermission: null,
    sessionId: "web_012345abcdef",
    querying: false,
    ...extra,
  });
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () => h(ChatPanel, { ...state } as never),
  });
  app.use(createPinia());
  app.mount(root);
  await flush();
  return { el: root, state };
}

function openInlineEditor(el: HTMLElement) {
  const editBtn = el.querySelector(
    `button[aria-label="${t("chat.editMessage")}"]`,
  ) as HTMLButtonElement | null;
  expect(editBtn).not.toBeNull();
  editBtn!.click();
}

function clickInlineSend(el: HTMLElement) {
  const sendBtn = el.querySelector(
    ".turn-editor-bar button.atlas-btn-primary",
  ) as HTMLButtonElement | null;
  expect(sendBtn).not.toBeNull();
  sendBtn!.click();
}

describe("ChatPanel replace-turn confirmation", () => {
  it("always prompts before resending and emits replace-turn only after confirmation", async () => {
    const onReplaceTurn = vi.fn();
    const preview = makePreview(false);
    const previewReplaceTurn = vi.fn().mockResolvedValue(preview);
    const { el } = await mount({ onReplaceTurn, previewReplaceTurn });

    openInlineEditor(el);
    await flush();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.value = "改写后的提问";
    textarea.dispatchEvent(new Event("input"));
    await flush();

    clickInlineSend(el);
    await flush();

    expect(previewReplaceTurn).toHaveBeenCalledWith("msg_012345abcdef");
    expect(onReplaceTurn).not.toHaveBeenCalled();

    const dialog = document.body.querySelector('[role="alertdialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog!.textContent).toContain(t("chat.replaceTurn.confirmTitle"));
    expect(dialog!.textContent).toContain(t("chat.replaceTurn.confirmBody"));

    // Cancelling closes the modal and keeps the draft open for further editing.
    const cancelBtn = dialog!.querySelector(".atlas-alert-btn--tertiary") as HTMLButtonElement;
    cancelBtn.click();
    await flush();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();
    expect((el.querySelector(".turn-editor-input") as HTMLTextAreaElement | null)?.value).toBe(
      "改写后的提问",
    );

    // Confirming emits replace-turn with the edited content.
    clickInlineSend(el);
    await flush();
    const confirmBtn = document.body.querySelector(
      '[role="alertdialog"] .atlas-alert-btn--primary',
    ) as HTMLButtonElement;
    expect(confirmBtn).not.toBeNull();
    expect(confirmBtn.textContent?.trim()).toBe(t("chat.replaceTurn.confirmResend"));
    confirmBtn.click();
    await flush();

    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).toHaveBeenCalledTimes(1);
    expect(onReplaceTurn).toHaveBeenCalledWith("msg_012345abcdef", "改写后的提问", preview);
  });

  it("shows the active-task cancellation warning and danger confirm button when tasks are running", async () => {
    const onReplaceTurn = vi.fn();
    const preview = makePreview(true);
    const previewReplaceTurn = vi.fn().mockResolvedValue(preview);
    const { el } = await mount({ onReplaceTurn, previewReplaceTurn });

    openInlineEditor(el);
    await flush();
    clickInlineSend(el);
    await flush();

    const dialog = document.body.querySelector('[role="alertdialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog!.textContent).toContain(t("chat.replaceTurn.confirmActiveBody"));

    const dangerBtn = dialog!.querySelector(".atlas-alert-btn--danger") as HTMLButtonElement;
    expect(dangerBtn).not.toBeNull();
    expect(dangerBtn.textContent?.trim()).toBe(t("chat.replaceTurn.confirmCancelAndResend"));
    dangerBtn.click();
    await flush();

    expect(onReplaceTurn).toHaveBeenCalledWith("msg_012345abcdef", "当前运行进度", preview);
  });

  it("keeps focus inside the confirm dialog across re-renders and dismisses on Escape", async () => {
    const onReplaceTurn = vi.fn();
    const previewReplaceTurn = vi.fn().mockResolvedValue(makePreview(true));
    const { el, state } = await mount({ onReplaceTurn, previewReplaceTurn, querying: true });

    openInlineEditor(el);
    await flush();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await flush();

    const dialog = document.body.querySelector('[role="alertdialog"]') as HTMLElement | null;
    expect(dialog).not.toBeNull();
    expect(document.activeElement).toBe(dialog);

    // Simulate live streaming re-render while modal is open: focus must stay on dialog.
    state.messages = [
      message("msg_012345abcdef", "user_input", "当前运行进度"),
      message("msg_123456abcdef", "assistant_response", "已完成 99 例，继续流式输出..."),
    ];
    await flush();
    expect(document.activeElement).toBe(dialog);

    // Escape closes the confirmation modal and returns focus to the inline editor.
    dialog!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await flush();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(document.activeElement).toBe(el.querySelector(".turn-editor-input"));
    expect(onReplaceTurn).not.toHaveBeenCalled();
  });

  it("blocks empty or whitespace-only drafts before pre-check or dialog", async () => {
    const onReplaceTurn = vi.fn();
    const previewReplaceTurn = vi.fn().mockResolvedValue(makePreview(false));
    const { el } = await mount({ onReplaceTurn, previewReplaceTurn });

    openInlineEditor(el);
    await flush();

    const textarea = el.querySelector(".turn-editor-input") as HTMLTextAreaElement;
    textarea.value = "   \n  ";
    textarea.dispatchEvent(new Event("input"));
    await flush();

    const sendBtn = el.querySelector(
      ".turn-editor-bar button.atlas-btn-primary",
    ) as HTMLButtonElement;
    expect(sendBtn.disabled).toBe(true);
    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await flush();

    expect(previewReplaceTurn).not.toHaveBeenCalled();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();
  });

  it("ignores stale preview responses after session switch and closes on newer remote turn", async () => {
    let resolvePreview!: (value: ReplaceTurnPreviewData | null) => void;
    const previewReplaceTurn = vi.fn(
      () =>
        new Promise<ReplaceTurnPreviewData | null>((resolve) => {
          resolvePreview = resolve;
        }),
    );
    const { el, state } = await mount({ previewReplaceTurn });

    openInlineEditor(el);
    await flush();
    clickInlineSend(el);
    await flush();

    // Switch session while preview is still in flight; late resolve must not open dialog.
    state.sessionId = "web_999999abcdef";
    await flush();
    resolvePreview(makePreview(true));
    await flush();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();

    // Re-open editor on the new session, open dialog, then simulate another device appending a newer user turn.
    const quickPreview = vi.fn().mockResolvedValue(makePreview(false));
    state.previewReplaceTurn = quickPreview;
    await flush();
    openInlineEditor(el);
    await flush();
    clickInlineSend(el);
    await flush();
    expect(document.body.querySelector('[role="alertdialog"]')).not.toBeNull();

    state.messages = [
      ...defaultMessages(),
      message("msg_newer0000001", "user_input", "另一端发出的新消息"),
    ];
    await flush();
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(el.querySelector(".turn-editor-input")).toBeNull();
  });

  it("does not open the confirmation dialog when previewReplaceTurn returns null", async () => {
    const onReplaceTurn = vi.fn();
    const previewReplaceTurn = vi.fn().mockResolvedValue(null);
    const { el } = await mount({ onReplaceTurn, previewReplaceTurn });

    openInlineEditor(el);
    await flush();
    clickInlineSend(el);
    await flush();

    expect(previewReplaceTurn).toHaveBeenCalledWith("msg_012345abcdef");
    expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
    expect(onReplaceTurn).not.toHaveBeenCalled();
  });

  it("clears body dialog-open class if unmounted while confirm modal is open", async () => {
    const previewReplaceTurn = vi.fn().mockResolvedValue(makePreview(false));
    const { el } = await mount({ previewReplaceTurn });

    openInlineEditor(el);
    await flush();
    clickInlineSend(el);
    await flush();

    expect(document.body.classList.contains("atlas-dialog-open")).toBe(true);
    app?.unmount();
    app = null;
    expect(document.body.classList.contains("atlas-dialog-open")).toBe(false);
  });
});
