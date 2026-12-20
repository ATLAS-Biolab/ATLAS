import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function msg(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "web_aabbccddeeff", display_content: "", ...partial } as DisplayMessage;
}

beforeEach(() => {
  localStorage.clear();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ activity: "idle" }))),
  );
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
  localStorage.clear();
  __resetLocaleForTests();
});

async function mountPanel(opts: {
  messages: DisplayMessage[];
  hideProcess?: boolean;
  readonly?: boolean;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth1", "alice", null, "user", "alice");

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: "",
        messages: opts.messages,
        pendingPermission: null,
        sessionId: "web_aabbccddeeff",
        querying: false,
        hideProcess: opts.hideProcess ?? false,
        readonly: opts.readonly ?? false,
        composerEnabled: !(opts.readonly ?? false),
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return root;
}

describe("ChatPanel canonical persisted run errors (P0-3)", () => {
  const sampleMessages: DisplayMessage[] = [
    msg({ id: "u1", message_type: "user_input", display_content: "Run long pipeline" }),
    msg({
      id: "t1",
      message_type: "tool_result",
      tool_name: "bash",
      display_content: "step 1 done",
    }),
    msg({
      id: "err_restart",
      message_type: "system",
      display_style: "error",
      display_content: "This turn was interrupted before completing.",
      is_error: true,
      data: { error_code: "run_interrupted", run_id: "arun_1" },
    }),
  ];

  it("renders canonical SYSTEM(is_error) visibly OUTSIDE collapsed process fold and reacts to locale changes", async () => {
    const el = await mountPanel({ messages: sampleMessages, hideProcess: false, readonly: false });

    // Process fold stays collapsed, yet the error block is visible outside it.
    const visibleErr = el.querySelector('.agent-final[data-message-id="err_restart"] .err-text');
    expect(visibleErr).not.toBeNull();
    expect(visibleErr?.textContent).toContain("意外中断");
    // Ensure the error is NOT hidden inside a collapsed <details> / .process-fold element.
    expect(visibleErr?.closest(".process-fold")).toBeNull();

    // Switching locale dynamically re-renders the error via wsErrorText.
    setLocalePreference("en-US");
    await nextTick();
    expect(visibleErr?.textContent).toContain("interrupted before completing");
  });

  it("also renders canonical SYSTEM(is_error) visibly in readonly and hideProcess modes", async () => {
    const readonlyEl = await mountPanel({
      messages: sampleMessages,
      hideProcess: false,
      readonly: true,
    });
    const roErr = readonlyEl.querySelector('.agent-final[data-message-id="err_restart"] .err-text');
    expect(roErr).not.toBeNull();
    expect(roErr?.textContent).toContain("意外中断");
    expect(roErr?.closest(".process-fold")).toBeNull();

    app?.unmount();
    root?.remove();
    app = null;
    root = null;

    const assistantEl = await mountPanel({
      messages: sampleMessages,
      hideProcess: true,
      readonly: false,
    });
    const paErr = assistantEl.querySelector(
      '.agent-final[data-message-id="err_restart"] .err-text',
    );
    expect(paErr).not.toBeNull();
    expect(paErr?.textContent).toContain("意外中断");
  });

  it("renders failed subagent canonical error in the Subagent Detail Dialog instead of noContent", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/messages")) {
          return new Response(
            JSON.stringify({
              items: [
                {
                  id: "sub_err_1",
                  session_id: "web_sub_run_fail",
                  message_type: "system",
                  display_style: "error",
                  display_content: "Subagent timed out due to inactivity.",
                  is_error: true,
                  data: { error_code: "subagent_timeout", run_id: "run_fail" },
                },
              ],
              has_more: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(JSON.stringify({ activity: "idle" }));
      }),
    );

    const el = await mountPanel({
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "Delegate work" }),
        msg({
          id: "tr_sub",
          message_type: "tool_result",
          tool_name: "delegate",
          is_error: true,
          display_content: "Subagent timed out",
          data: {
            status: "failed",
            subagent_runs: [
              {
                run_id: "run_fail",
                agent_id: "lit-researcher",
                status: "failed",
                session_id: "web_sub_run_fail",
                progress_message: {
                  id: "sub_err_1",
                  session_id: "web_sub_run_fail",
                  message_type: "system",
                  display_style: "error",
                  display_content: "Subagent timed out due to inactivity.",
                  is_error: true,
                  data: { error_code: "subagent_timeout", run_id: "run_fail" },
                },
              },
            ],
          },
        }),
      ],
    });

    // Expand the「已处理」fold to inspect the failed subagent card & open its detail dialog.
    const foldBtn = el.querySelector(".process-sum") as HTMLButtonElement | null;
    expect(foldBtn).not.toBeNull();
    foldBtn?.click();
    await nextTick();

    const cardBtn = el.querySelector(".subagent-card") as HTMLButtonElement | null;
    expect(cardBtn).not.toBeNull();
    expect(cardBtn?.textContent).toContain("超时");

    cardBtn?.click();
    await nextTick();
    await new Promise((resolve) => setTimeout(resolve, 20));
    await nextTick();

    const answerSection = document.querySelector(".subagent-detail-answer");
    expect(answerSection).not.toBeNull();
    expect(answerSection?.textContent).toContain("超时");
    expect(answerSection?.querySelector(".subagent-detail-empty")).toBeNull();
  });
});
