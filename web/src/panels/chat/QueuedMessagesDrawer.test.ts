import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toastItems, useToast } from "@/composables/useToast";
import ChatPanel from "@/panels/ChatPanel.vue";
import type { QueuedMessageItem } from "@/types/stream";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function makeQueued(id: string, content: string): QueuedMessageItem {
  return { id, content, created_at: "2026-12-17T14:00:00Z" };
}

function clearToasts() {
  const toast = useToast();
  for (const item of [...toastItems()]) toast.dismiss(item.id);
}

beforeEach(() => {
  clearToasts();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async () => new Response(JSON.stringify([]))),
  );
});

afterEach(() => {
  clearToasts();
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

async function mountQueuePanel(options: {
  querying?: boolean;
  cancelling?: boolean;
  queued?: QueuedMessageItem[];
  messagesEmpty?: boolean;
  composerHint?: string;
  onSend?: (...args: unknown[]) => void;
  onCancel?: () => void;
  onQueueSend?: (...args: unknown[]) => void;
  onQueueEdit?: (...args: unknown[]) => void;
  onQueueDelete?: (...args: unknown[]) => void;
} = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  root = document.createElement("div");
  document.body.appendChild(root);
  const modelValue = ref("");
  const querying = ref(options.querying ?? true);
  const cancelling = ref(options.cancelling ?? false);
  const queued = ref<QueuedMessageItem[]>(options.queued ?? []);
  const messages = options.messagesEmpty
    ? []
    : [{ id: "u1", session_id: "web_012345abcdef", message_type: "user_input", display_content: "A" }];

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: modelValue.value,
        "onUpdate:modelValue": (v: string) => {
          modelValue.value = v;
        },
        messages,
        pendingPermission: null,
        sessionId: "web_012345abcdef",
        querying: querying.value,
        cancelling: cancelling.value,
        queueEnabled: true,
        queuedMessages: queued.value,
        composerHint: options.composerHint,
        onSend: options.onSend,
        onCancel: options.onCancel,
        onQueueSend: options.onQueueSend,
        onQueueEdit: options.onQueueEdit,
        onQueueDelete: options.onQueueDelete,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return { el: root, modelValue, querying, cancelling, queued };
}

describe("ChatPanel queued messages & single-button toggle", () => {
  it("shows exact running placeholder and toggles Stop <-> Send when typing and submitting", async () => {
    const onSend = vi.fn();
    const { el, modelValue } = await mountQueuePanel({ querying: true, onSend });
    const textarea = el.querySelector<HTMLElement>(".composer-textarea")!;

    expect(textarea.getAttribute("data-placeholder")).toBe("输入消息，随时引导ATLAS");
    expect(el.querySelector('button[title="停止生成"]')).not.toBeNull();
    expect(el.querySelector('button[title="加入待发送队列"]')).toBeNull();

    // Typing switches the primary button back to Send (queue tooltip).
    modelValue.value = "next step";
    await nextTick();
    const queueBtn = el.querySelector<HTMLButtonElement>('button[title="加入待发送队列"]');
    expect(queueBtn).not.toBeNull();
    expect(el.querySelector('button[title="停止生成"]')).toBeNull();

    // Clicking sends & clears input -> button flips right back to Stop.
    queueBtn!.click();
    await nextTick();
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(modelValue.value).toBe("");
    expect(el.querySelector('button[title="停止生成"]')).not.toBeNull();
  });

  it("keeps Stop button and shows full hint when queue reaches 3 items", async () => {
    const onSend = vi.fn();
    const { el, modelValue } = await mountQueuePanel({
      querying: true,
      queued: [makeQueued("m1", "1"), makeQueued("m2", "2"), makeQueued("m3", "3")],
      onSend,
    });
    const textarea = el.querySelector<HTMLElement>(".composer-textarea")!;
    expect(textarea.getAttribute("data-placeholder")).toBe("待发送已满（3/3），可先发送或删除…");

    modelValue.value = "fourth";
    await nextTick();
    expect(el.querySelector('button[title="停止生成"]')).not.toBeNull();
    expect(el.querySelector('button[title="加入待发送队列"]')).toBeNull();

    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await nextTick();
    expect(onSend).not.toHaveBeenCalled();
    expect(el.querySelector(".composer-hint")).toBeNull();
    const toasts = toastItems().filter(
      (item) => item.variant === "warning" && item.title === "最多排队 3 条，请先发送或删除已有消息",
    );
    expect(toasts).toHaveLength(1);
  });

  it("keeps disabled Stopping button while cancelling even if user types", async () => {
    const { el, modelValue } = await mountQueuePanel({ querying: true, cancelling: true });
    modelValue.value = "draft";
    await nextTick();
    const btn = el.querySelector<HTMLButtonElement>('button[title="正在停止…"]');
    expect(btn).not.toBeNull();
    expect(btn!.disabled).toBe(true);
  });

  it("supports send-now, inline edit, delete, collapse, and paused subtitle", async () => {
    const onQueueSend = vi.fn();
    const onQueueEdit = vi.fn();
    const onQueueDelete = vi.fn();
    const { el, querying } = await mountQueuePanel({
      querying: true,
      queued: [makeQueued("m1", "hello queue")],
      onQueueSend,
      onQueueEdit,
      onQueueDelete,
    });

    const drawer = el.querySelector<HTMLElement>('[data-testid="queued-messages-drawer"]')!;
    expect(drawer).not.toBeNull();
    expect(drawer.textContent).toContain("待发送消息");
    expect(drawer.textContent).toContain("1");
    expect(drawer.textContent).toContain("当前任务完成后自动发送");

    drawer.querySelector<HTMLButtonElement>('button[title="打断当前并立即发送"]')!.click();
    expect(onQueueSend).toHaveBeenCalledWith("m1");

    // Inline edit flow
    drawer.querySelector<HTMLButtonElement>('button[title="编辑"]')!.click();
    await nextTick();
    expect(drawer.querySelector('button[title="删除"]')).toBeNull();
    const input = drawer.querySelector<HTMLInputElement>(".queued-drawer__input")!;
    input.value = "updated queue";
    input.dispatchEvent(new Event("input"));
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await nextTick();
    expect(onQueueEdit).toHaveBeenCalledWith("m1", "updated queue");

    // Delete flow
    drawer.querySelector<HTMLButtonElement>('button[title="删除"]')!.click();
    expect(onQueueDelete).toHaveBeenCalledWith("m1");

    // Collapse / expand
    const head = drawer.querySelector<HTMLButtonElement>(".queued-drawer__head")!;
    expect(head.getAttribute("aria-expanded")).toBe("true");
    head.click();
    await nextTick();
    expect(head.getAttribute("aria-expanded")).toBe("false");

    // Paused subtitle when idle
    querying.value = false;
    await nextTick();
    expect(drawer.textContent).toContain("已暂停自动发送");
    expect(drawer.querySelector('button[title="立即发送"]')).not.toBeNull();
  });

  it("exits hero-empty layout when queued items exist with no messages", async () => {
    const { el } = await mountQueuePanel({
      querying: false,
      messagesEmpty: true,
      queued: [makeQueued("m1", "waiting")],
    });
    expect(el.querySelector(".composer--hero-empty")).toBeNull();
  });

  it("preserves newlines in inline edit textarea and skips emit when unchanged", async () => {
    const onQueueEdit = vi.fn();
    const { el } = await mountQueuePanel({
      querying: true,
      queued: [makeQueued("m1", "line1\nline2")],
      onQueueEdit,
    });
    const drawer = el.querySelector<HTMLElement>('[data-testid="queued-messages-drawer"]')!;
    drawer.querySelector<HTMLButtonElement>('button[title="编辑"]')!.click();
    await nextTick();
    const area = drawer.querySelector<HTMLTextAreaElement>("textarea.queued-drawer__input")!;
    expect(area).not.toBeNull();
    expect(area.value).toBe("line1\nline2");

    // Unchanged Enter cancels without emitting PATCH.
    area.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await nextTick();
    expect(onQueueEdit).not.toHaveBeenCalled();

    // Edited multiline content preserves newline.
    drawer.querySelector<HTMLButtonElement>('button[title="编辑"]')!.click();
    await nextTick();
    const area2 = drawer.querySelector<HTMLTextAreaElement>("textarea.queued-drawer__input")!;
    area2.value = "line1\nline2 edited";
    area2.dispatchEvent(new Event("input"));
    area2.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await nextTick();
    expect(onQueueEdit).toHaveBeenCalledWith("m1", "line1\nline2 edited");
  });

  it("does not show running guide placeholder while cancelling", async () => {
    const { el } = await mountQueuePanel({ querying: true, cancelling: true });
    const textarea = el.querySelector<HTMLElement>(".composer-textarea")!;
    expect(textarea.getAttribute("data-placeholder")).not.toBe("输入消息，随时引导ATLAS");
  });

  it("routes composerHint through shared warning toast instead of below composer", async () => {
    const { el } = await mountQueuePanel({
      querying: false,
      composerHint: "未配置 LLM 凭证",
    });
    expect(el.querySelector(".composer-hint")).toBeNull();
    expect(
      toastItems().some((item) => item.variant === "warning" && item.title === "未配置 LLM 凭证"),
    ).toBe(true);
  });
});
