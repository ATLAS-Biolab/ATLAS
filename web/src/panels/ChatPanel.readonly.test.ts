import { createPinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import type { DisplayMessage, PermissionRequestPayload } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

function message(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "snapshot:s1", display_content: "", ...partial } as DisplayMessage;
}

async function mountChat(
  messages: DisplayMessage[],
  readonly = true,
  runtimeProps?: () => {
    querying?: boolean;
    pendingPermission?: PermissionRequestPayload | null;
    linkWorkspacePaths?: boolean;
    historyLoading?: boolean;
    messages?: DisplayMessage[];
    welcomeMessage?: string;
  },
): Promise<HTMLElement> {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(ChatPanel, {
        readonly,
        hideHead: true,
        modelValue: "",
        messages,
        pendingPermission: null,
        ...runtimeProps?.(),
      }),
  });
  app.use(createPinia());
  app.mount(root);
  await nextTick();
  return root;
}

describe("ChatPanel readonly", () => {
  it("shows the conversation and final answers without composer or process", async () => {
    const el = await mountChat([
      message({ id: "u1", message_type: "user_input", display_content: "Analyse P2Y14" }),
      message({
        id: "a1",
        message_type: "assistant_response",
        display_content: "Setting up the work plan.",
      }),
      message({ id: "t1", message_type: "tool_result", tool_name: "web_search" }),
      message({
        id: "a2",
        message_type: "assistant_response",
        display_content: "P2Y14 is worth pursuing.",
      }),
    ]);

    expect(el.querySelector(".ububble")?.textContent).toContain("Analyse P2Y14");
    expect(el.textContent).toContain("P2Y14 is worth pursuing.");
    expect(el.textContent).not.toContain("Setting up the work plan.");
    expect(el.querySelector(".composer")).toBeNull();
    expect(el.querySelector(".process-fold")).toBeNull();
  });

  it("marks user messages the personal assistant sent", async () => {
    const el = await mountChat([
      message({
        id: "u1",
        message_type: "user_input",
        display_content: "Run docking",
        data: { origin: "assistant" },
      }),
      message({ id: "a1", message_type: "assistant_response", display_content: "Done." }),
      message({ id: "u2", message_type: "user_input", display_content: "Thanks" }),
      message({ id: "a2", message_type: "assistant_response", display_content: "Welcome." }),
    ]);
    expect(el.querySelectorAll('[data-testid="assistant-origin"]')).toHaveLength(1);
    const bubble = el.querySelector('[data-message-id="u1"]');
    expect(bubble?.querySelector('[data-testid="assistant-origin"]')).not.toBeNull();
  });
});

it("shows only the welcome on empty assistant history", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ activity: "idle" }))));
  const historyLoading = ref(true);
  const messages = ref<DisplayMessage[]>([]);
  const welcome = "Hi, I’m Atlas. What’s on your mind?";
  const root = await mountChat([], false, () => ({
    historyLoading: historyLoading.value,
    messages: messages.value,
    welcomeMessage: welcome,
  }));
  expect(root.textContent).not.toContain(welcome);

  historyLoading.value = false;
  await nextTick();
  expect(root.querySelector(".turn.agent .atext")?.textContent).toBe(welcome);
  expect(root.querySelector(".chat-starters")).toBeNull();

  messages.value = [
    message({ id: "u1", message_type: "user_input", display_content: "An existing conversation" }),
  ];
  await nextTick();
  expect(root.textContent).not.toContain(welcome);
  expect(root.textContent).toContain("An existing conversation");
});

it("labels a skipped dispatch as skipped in the tool trace", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ activity: "done" }))));
  const el = await mountChat([
    message({ id: "u1", message_type: "user_input", display_content: "Send a task" }),
    message({
      id: "t1",
      message_type: "tool_result",
      tool_name: "project_dispatch",
      data: { code: "user_skipped" },
    }),
    message({
      id: "a1",
      message_type: "assistant_response",
      display_content: "已跳过派发，任务未发出。",
    }),
  ], false);
  el.querySelector<HTMLButtonElement>(".process-sum")?.click();
  await nextTick();
  expect(el.querySelector(".process-step-sum .k")?.textContent).toBe("已跳过派发");
});

it("presents an explicit dispatch choice as waiting while the turn is occupied", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ activity: "running" }))));
  const pending = ref<PermissionRequestPayload | null>({
    request_id: "perm_dispatch",
    tool_name: "project_dispatch",
    operation: "execute",
    parameters: { project_name: "Project", instruction: "Review the notes." },
    timeout_seconds: null,
  });
  const el = await mountChat([
    message({ id: "u1", message_type: "user_input", display_content: "Send a task" }),
    message({
      id: "t1",
      message_type: "tool_call",
      tool_name: "project_dispatch",
      tool_call_id: "call_dispatch",
    }),
  ], false, () => ({ querying: true, pendingPermission: pending.value }));

  expect(el.querySelector(".turn-outcome")?.textContent).toBe("等待确认");
  expect(el.querySelector(".thinking-hint, .trace-run, .action-btn--busy")).toBeNull();
  expect(el.querySelector('button[title="发送"]')?.hasAttribute("disabled")).toBe(true);
  expect(el.querySelector(".composer-textarea")?.getAttribute("contenteditable")).toBe("true");

  pending.value = null;
  await nextTick();
  expect(el.querySelector(".turn-outcome")).toBeNull();
  expect(el.querySelector('button[title="停止生成"]')).not.toBeNull();
});

it("keeps project file paths as text in assistant replies and preserves project links", async () => {
  const el = await mountChat([
    message({ id: "u1", message_type: "user_input", display_content: "Where is the report?" }),
    message({
      id: "a1",
      message_type: "assistant_response",
      display_content: "See `/workspace/report.md` and [notes](/shared/notes.md) in [the project](/agent?project=p1).",
    }),
  ], true, () => ({ linkWorkspacePaths: false }));
  expect(el.querySelector(".file-chip")).toBeNull();
  expect(el.textContent).toContain("/workspace/report.md");
  expect(el.querySelector("a.md-app-link")?.getAttribute("href")).toBe("/agent?project=p1");
});
