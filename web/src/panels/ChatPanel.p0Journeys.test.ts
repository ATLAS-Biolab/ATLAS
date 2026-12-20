/**
 * Frontend E2E user-journey verification for P0 long-task reliability & SSE stream isolation.
 *
 * Feeds exact backend StreamEvents and REST payloads into the real
 * useChatEvents + useChatStore + ChatPanel.vue + useReviewSession stack
 * while strictly monitoring Vue errorHandler, warnHandler, and console.error
 * so ANY runtime exception or rendering anomaly fails the test immediately.
 */
import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useReviewSession } from "@/composables/useReviewSession";
import { useChatEvents } from "@/composables/useSessionStream";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import type { StreamEvent, StreamEventType } from "@/types/stream";
import type { DisplayMessage } from "@/types/message";

const FORBIDDEN_UI_TERMS = [
  "503",
  "502",
  "process_restart",
  "heartbeat",
  "运行实例失联",
  "服务重启",
  "RuntimeError",
  "LlmApiError",
  "agent_runs",
  "192.168.",
];

const SESSION_ID = "web_e2e000000001";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
let vueErrors: unknown[] = [];
let vueWarnings: string[] = [];
let consoleErrorSpy: ReturnType<typeof vi.spyOn> | null = null;
let nextSeq = 1;

function ev(
  type: StreamEventType,
  payload: Record<string, unknown>,
  opts?: {
    session_id?: string;
    root_session_id?: string;
    run_id?: string;
    parent_tool_call_id?: string;
  },
): StreamEvent {
  const seq = nextSeq++;
  return {
    seq,
    event_id: `ev_${seq}`,
    type,
    timestamp: "2026-12-09T09:00:00Z",
    session_id: opts?.session_id ?? SESSION_ID,
    root_session_id: opts?.root_session_id ?? SESSION_ID,
    ...(opts?.run_id ? { run_id: opts.run_id } : {}),
    ...(opts?.parent_tool_call_id ? { parent_tool_call_id: opts.parent_tool_call_id } : {}),
    payload,
  };
}

function assertNoPlatformLeakInUi(text: string) {
  for (const term of FORBIDDEN_UI_TERMS) {
    expect(text).not.toContain(term);
  }
}

function assertStrictMonitorClean() {
  expect(vueErrors).toEqual([]);
  expect(vueWarnings).toEqual([]);
  const unexpectedConsoleErrors = (consoleErrorSpy?.mock.calls ?? []).filter(
    (args: unknown[]) => !String(args[0] ?? "").includes("KaTeX"),
  );
  expect(unexpectedConsoleErrors).toEqual([]);
}

beforeEach(() => {
  localStorage.clear();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  vueErrors = [];
  vueWarnings = [];
  nextSeq = 1;
  consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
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
  consoleErrorSpy?.mockRestore();
  consoleErrorSpy = null;
  vi.unstubAllGlobals();
  localStorage.clear();
  __resetLocaleForTests();
});

async function mountLiveChat(opts?: { hideProcess?: boolean; readonly?: boolean }) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth1", "alice", null, "user", "alice");
  const chat = useChatStore();
  chat.setChatId(SESSION_ID);
  const stream = useChatEvents();

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: "",
        messages: chat.messages,
        subagentRuns: chat.subagentRuns,
        streamingReasoning: chat.streamingReasoning,
        streamingReasoningDone: chat.streamingReasoningDone,
        streamingReasoningItemId: chat.streamingReasoningItemId,
        pendingPermission: null,
        sessionId: chat.chatId || SESSION_ID,
        querying: chat.querying,
        hideProcess: opts?.hideProcess ?? false,
        readonly: opts?.readonly ?? false,
        composerEnabled: !(opts?.readonly ?? false),
      }),
  });
  app.config.errorHandler = (err) => {
    vueErrors.push(err);
  };
  app.config.warnHandler = (msg) => {
    vueWarnings.push(msg);
  };
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return { el: root, chat, stream };
}

describe("Frontend E2E P0 user journeys (strict zero-error/zero-warning monitor)", () => {
  it("Journey A: mid-stream crash -> canonical error -> reconnect snapshot -> Turn 2 clean stream -> locale switch", async () => {
    const { el, chat, stream } = await mountLiveChat();

    // Turn 1: starts, streams partial chunks on canonical item_id, then crashes with canonical SYSTEM(is_error)
    stream.handleEvent(ev("run.state", { state: "running" }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "帮我跑长程分析",
          message_index: 0,
        },
      }),
    );
    stream.handleEvent(
      ev("item.started", {
        item_id: "msg_a1_partial",
        message_type: "assistant_response",
      }),
    );
    stream.handleEvent(
      ev("item.delta", {
        item_id: "msg_a1_partial",
        channel: "text",
        delta: "正在分析第 1 步，突然...",
        done: false,
      }),
    );
    await nextTick();
    expect(chat.querying).toBe(true);

    // Backend persists & yields single canonical error message.
    const canonicalError: DisplayMessage = {
      id: "msg_err_1",
      session_id: SESSION_ID,
      message_type: "system",
      display_style: "error",
      display_content: "This turn was interrupted before completing.",
      is_error: true,
      message_index: 1,
      data: { error_code: "run_interrupted", run_id: "arun_001" },
    };
    stream.handleEvent(ev("item.completed", { item: canonicalError }));
    stream.handleEvent(ev("run.state", { state: "interrupted" }));
    await nextTick();

    // 1. querying cleanly unlocked; error visible outside fold!
    expect(chat.querying).toBe(false);
    expect(chat.inFlightStreamId).toBeNull();
    const errNodes = el.querySelectorAll('.agent-final[data-message-id="msg_err_1"] .err-text');
    expect(errNodes).toHaveLength(1);
    expect(errNodes[0]?.textContent).toContain("意外中断");
    expect(errNodes[0]?.closest(".process-fold")).toBeNull();
    assertNoPlatformLeakInUi(el.textContent || "");

    // 2. Reconnect stream.snapshot with exact same DB history -> ZERO duplicate error bubbles!
    stream.handleEvent(
      ev("stream.snapshot", {
        snapshot_seq: 10,
        messages: [
          {
            id: "msg_u1",
            session_id: SESSION_ID,
            message_type: "user_input",
            display_content: "帮我跑长程分析",
            message_index: 0,
          },
          canonicalError,
        ],
        has_more: false,
        total: 2,
        querying: false,
      }),
    );
    await nextTick();
    expect(el.querySelectorAll('.agent-final[data-message-id="msg_err_1"]')).toHaveLength(1);

    // 3. Turn 2 starts streaming on fresh canonical id: no leaked Turn 1 prefix!
    stream.handleEvent(ev("run.state", { state: "running" }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_u2",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "继续",
          message_index: 2,
        },
      }),
    );
    stream.handleEvent(
      ev("item.started", {
        item_id: "msg_a2",
        message_type: "assistant_response",
      }),
    );
    stream.handleEvent(
      ev("item.delta", {
        item_id: "msg_a2",
        channel: "text",
        delta: "已核对进度，继续完成。",
        done: false,
      }),
    );
    await nextTick();
    const liveStreamMsg = chat.messages.find((m) => m.id === "msg_a2");
    expect(liveStreamMsg?.display_content).toBe("已核对进度，继续完成。");
    expect(liveStreamMsg?.display_content).not.toContain("正在分析第 1 步");

    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_a2",
          session_id: SESSION_ID,
          message_type: "assistant_response",
          display_content: "已核对进度，继续完成。",
          message_index: 3,
        },
      }),
    );
    stream.handleEvent(ev("run.state", { state: "done" }));
    await nextTick();
    expect(chat.querying).toBe(false);

    // 4. Switch locale zh-CN -> en-US dynamically without error or platform jargon.
    setLocalePreference("en-US");
    await nextTick();
    const enErr = el.querySelector('.agent-final[data-message-id="msg_err_1"] .err-text');
    expect(enErr?.textContent).toContain("interrupted before completing");
    assertNoPlatformLeakInUi(el.textContent || "");

    assertStrictMonitorClean();
  });

  it("Journey B: job_wake crash, loud budget handoff, and HITL ask_user + deferred job_callback render cleanly", async () => {
    const { el, stream } = await mountLiveChat();

    stream.handleEvent(
      ev("stream.snapshot", {
        snapshot_seq: 1,
        messages: [
          {
            id: "msg_u1",
            session_id: SESSION_ID,
            message_type: "user_input",
            display_content: "提交 11 批 siRNA 并等我确认参数",
            message_index: 0,
          },
          {
            id: "msg_ask",
            session_id: SESSION_ID,
            message_type: "tool_result",
            tool_name: "ask_user",
            display_content: "",
            message_index: 1,
            data: {
              kind: "feedback.confirm",
              spec: { title: "确认继续汇总？", confirm_label: "继续" },
            },
          },
          {
            id: "msg_cb_1",
            session_id: SESSION_ID,
            message_type: "system",
            display_content: "",
            message_index: 2,
            data: { source: "job_callback", job_id: "batch_5", state: "completed" },
          },
          {
            id: "msg_u2",
            session_id: SESSION_ID,
            message_type: "user_input",
            display_content: "继续",
            message_index: 3,
          },
          {
            id: "msg_handoff",
            session_id: SESSION_ID,
            message_type: "assistant_response",
            display_content: "后台任务 batch_11 已结束，但自动连续唤醒已达上限；请回复「继续」。",
            message_index: 4,
          },
          {
            id: "msg_cb_2",
            session_id: SESSION_ID,
            message_type: "system",
            display_content: "",
            message_index: 5,
            data: { source: "job_callback", job_id: "batch_12", state: "completed" },
          },
          {
            id: "msg_wake_err",
            session_id: SESSION_ID,
            message_type: "system",
            display_style: "error",
            display_content: "Model service request failed.",
            is_error: true,
            message_index: 6,
            data: { error_code: "llm_api_error", run_id: "arun_wake_err" },
          },
        ],
        has_more: false,
        total: 7,
        querying: false,
      }),
    );
    await nextTick();

    expect(el.textContent).toContain("后台任务 batch_11 已结束");
    const wakeErrNode = el.querySelector(
      '.agent-final[data-message-id="msg_wake_err"] .err-text',
    );
    expect(wakeErrNode).not.toBeNull();
    expect(wakeErrNode?.textContent).toContain("模型接口报错");
    expect(wakeErrNode?.closest(".process-fold")).toBeNull();
    assertNoPlatformLeakInUi(el.textContent || "");

    assertStrictMonitorClean();
  });

  it("Journey C: hideProcess (Personal Assistant) & readonly render pre-output errors cleanly with zero console errors", async () => {
    for (const mode of [
      { hideProcess: true, readonly: false },
      { hideProcess: false, readonly: true },
    ]) {
      const { el, stream } = await mountLiveChat(mode);
      stream.handleEvent(
        ev("stream.snapshot", {
          snapshot_seq: 1,
          messages: [
            {
              id: "msg_u_only",
              session_id: SESSION_ID,
              message_type: "user_input",
              display_content: "整理项目周报",
              message_index: 0,
            },
            {
              id: "msg_err_only",
              session_id: SESSION_ID,
              message_type: "system",
              display_style: "error",
              display_content: "Context exceeded the model window limit.",
              is_error: true,
              message_index: 1,
              data: { error_code: "context_over_budget", run_id: "arun_pa" },
            },
          ],
          has_more: false,
          total: 2,
          querying: false,
        }),
      );
      await nextTick();

      const node = el.querySelector('.agent-final[data-message-id="msg_err_only"] .err-text');
      expect(node).not.toBeNull();
      expect(node?.textContent).toContain("上下文");
      assertNoPlatformLeakInUi(el.textContent || "");

      app?.unmount();
      root?.remove();
      app = null;
      root = null;
    }

    assertStrictMonitorClean();
  });

  it("Journey D: Review companion interrupted reload + live failure converge cleanly with zero errors", async () => {
    setActivePinia(createPinia());
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/messages")) {
          return new Response(JSON.stringify({ items: [], has_more: false }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(
          JSON.stringify({
            items: [
              {
                session_id: "web_review_int",
                anchor_message_id: "msg_ans_1",
                status: "interrupted",
                body: "",
                suggestions: [],
                error_code: "run_interrupted",
                error_message: "This turn was interrupted before completing.",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    const sourceId = ref<string | null>(SESSION_ID);
    const review = useReviewSession(sourceId);
    await new Promise((resolve) => setTimeout(resolve, 25));

    const view = review.viewFor("msg_ans_1");
    expect(view).not.toBeNull();
    expect(view?.querying).toBe(false);
    expect(view?.error).toContain("意外中断");
    assertNoPlatformLeakInUi(view?.error || "");
    assertStrictMonitorClean();
  });

  it("Journey E: Tool doom loop (nudge -> hard-blocked -> pivot) renders cleanly live and after F5 reload", async () => {
    const { chat, stream, el } = await mountLiveChat();

    stream.handleEvent(ev("run.state", { state: "running" }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_dl_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "运行探针脚本",
          message_index: 0,
        },
      }),
    );

    for (let i = 1; i <= 6; i += 1) {
      const isBlocked = i === 5;
      const isPivotOk = i === 6;
      const callId = `dl_call_${i}`;
      stream.handleEvent(
        ev("item.started", {
          item_id: `ephem_tc_${i}`,
          message_type: "tool_call",
          tool_name: "lab_probe",
          tool_call_id: callId,
          display_content: `attempt ${i}`,
        }),
      );
      stream.handleEvent(
        ev("item.completed", {
          item: {
            id: `msg_tr_${i}`,
            session_id: SESSION_ID,
            message_type: "tool_result",
            tool_name: "lab_probe",
            tool_call_id: callId,
            is_error: !isPivotOk,
            display_content: isBlocked
              ? "lab_probe 已拦截（连续重复相同调用）"
              : isPivotOk
                ? "probe ok"
                : "probe failed",
            data: isBlocked
              ? { code: "tool_loop_blocked" }
              : isPivotOk
                ? { summary: "probe ok" }
                : { summary: "probe failed" },
            message_index: i * 2,
          },
        }),
      );
    }

    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_dl_final",
          session_id: SESSION_ID,
          message_type: "assistant_response",
          display_content: "已切换参数完成检测：Kd = 1.4 nM。",
          message_index: 13,
        },
      }),
    );
    stream.handleEvent(ev("run.state", { state: "done" }));
    await nextTick();

    expect(chat.querying).toBe(false);
    expect(el.textContent).toContain("Kd = 1.4 nM");
    const toolResults = chat.messages.filter((m) => m.message_type === "tool_result");
    expect(toolResults).toHaveLength(6);
    expect(toolResults[4]?.is_error).toBe(true);
    expect(el.querySelectorAll(".tool-running, .spinner").length).toBe(0);
    assertNoPlatformLeakInUi(el.textContent || "");

    // F5 reload via stream.snapshot preserves exact final state without console/Vue errors
    stream.handleEvent(
      ev("stream.snapshot", {
        snapshot_seq: 50,
        messages: chat.messages.filter((m) => m.message_type !== "tool_call"),
        has_more: false,
        total: chat.messages.filter((m) => m.message_type !== "tool_call").length,
        querying: false,
      }),
    );
    await nextTick();
    expect(el.textContent).toContain("Kd = 1.4 nM");
    assertStrictMonitorClean();
  });

  it("Journey F: Bare </thought>/content_filter run_error recovery + Dream proactive message render cleanly", async () => {
    const { chat, stream, el } = await mountLiveChat();

    stream.handleEvent(ev("run.state", { state: "running" }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_f_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "分析化合物毒性",
          message_index: 0,
        },
      }),
    );
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_f_err1",
          session_id: SESSION_ID,
          message_type: "system",
          display_style: "error",
          display_content: "Model service request failed.",
          is_error: true,
          message_index: 1,
          data: { error_code: "llm_api_error", run_id: "arun_p1_f" },
        },
      }),
    );
    stream.handleEvent(ev("run.state", { state: "failed" }));
    await nextTick();

    expect(chat.querying).toBe(false);
    expect(el.querySelector('.agent-final[data-message-id="msg_f_err1"] .err-text')).not.toBeNull();
    assertNoPlatformLeakInUi(el.textContent || "");
    expect(el.textContent).not.toContain("</thought>");

    stream.handleEvent(
      ev("stream.snapshot", {
        snapshot_seq: 20,
        messages: [
          ...chat.messages,
          {
            id: "msg_dream_proactive",
            session_id: SESSION_ID,
            message_type: "assistant_response",
            display_content:
              "在 [Kinase Lead](/agent?project=p1&session=s1) 中发现 Compound_Z hERG = 0.38 uM，需要对比吗？",
            message_index: 2,
            data: { source: "assistant_dream" },
          },
        ],
        has_more: false,
        total: 3,
        querying: false,
      }),
    );
    await nextTick();

    expect(el.textContent).toContain("Compound_Z hERG = 0.38 uM");
    const link = el.querySelector('a[href="/agent?project=p1&session=s1"]');
    expect(link).not.toBeNull();
    assertNoPlatformLeakInUi(el.textContent || "");
    assertStrictMonitorClean();
  });

  it("Journey G: Live interleaved subagent events during main streaming render ZERO duplicate assistant bubbles (web_05f0a87b02bf regression)", async () => {
    const { chat, stream, el } = await mountLiveChat();

    stream.handleEvent(ev("run.state", { state: "running" }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_g_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "复核 TIMP-1 阻断假设并同时查文献",
          message_index: 0,
        },
      }),
    );

    // Background subagent is already running when main starts streaming reasoning + text.
    stream.handleEvent(
      ev(
        "run.state",
        {
          state: "running",
          agent_id: "clinical-literature-expert",
          agent_name: "临床与文献情报专家",
        },
        {
          session_id: "web_sub_run_5f770274701d",
          root_session_id: SESSION_ID,
          run_id: "run_5f770274701d",
        },
      ),
    );

    stream.handleEvent(
      ev("item.started", {
        item_id: "msg_g_mid",
        message_type: "assistant_response",
      }),
    );
    stream.handleEvent(
      ev("item.delta", {
        item_id: "msg_g_mid",
        channel: "reasoning",
        delta: "核对稳态比与敲除代偿",
        done: true,
      }),
    );
    stream.handleEvent(
      ev("item.delta", {
        item_id: "msg_g_mid",
        channel: "text",
        delta: "修正一：TIMP-1 稳态比约为 100 倍。",
        done: false,
      }),
    );

    // Interleave 4 subagent progress events DURING main text streaming!
    for (let i = 1; i <= 4; i += 1) {
      stream.handleEvent(
        ev(
          "item.completed",
          {
            item: {
              id: `sub_step_${i}`,
              session_id: "web_sub_run_5f770274701d",
              message_type: "tool_result",
              tool_name: "web_search",
              display_content: `literature hit ${i}`,
            },
          },
          {
            session_id: "web_sub_run_5f770274701d",
            root_session_id: SESSION_ID,
            run_id: "run_5f770274701d",
          },
        ),
      );
    }

    // Complete main intermediate text on the exact same canonical item_id.
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_g_mid",
          session_id: SESSION_ID,
          message_type: "assistant_response",
          display_content: "修正一：TIMP-1 稳态比约为 100 倍。两路都在跑。",
          message_index: 1,
          data: { reasoning_content: "核对稳态比与敲除代偿" },
        },
      }),
    );
    await nextTick();

    // Main message list NEVER received subagent rows, and contains exactly ONE assistant bubble!
    expect(chat.messages.filter((m) => m.message_type === "assistant_response")).toHaveLength(1);
    expect(chat.messages.some((m) => m.display_style === "subagent")).toBe(false);

    // DOM contains the text ONCE (zero duplication!), plus the isolated live subagent card!
    const renderedText = el.textContent || "";
    expect(renderedText.split("修正一：TIMP-1 稳态比约为 100 倍").length - 1).toBe(1);
    const subCard = el.querySelector<HTMLElement>(".subagent-card");
    expect(subCard).not.toBeNull();
    expect(subCard?.textContent).toContain("临床与文献情报专家");
    expect(subCard?.querySelector(".subagent-card-meta")?.textContent?.trim()).toBe("已搜索网页");

    // Finish subagent and main turn cleanly.
    stream.handleEvent(
      ev(
        "run.state",
        { state: "done", agent_id: "clinical-literature-expert", output: "文献核对完成" },
        {
          session_id: "web_sub_run_5f770274701d",
          root_session_id: SESSION_ID,
          run_id: "run_5f770274701d",
        },
      ),
    );
    stream.handleEvent(ev("run.state", { state: "done" }));
    await nextTick();

    expect(chat.querying).toBe(false);
    expect((el.textContent || "").split("修正一：TIMP-1 稳态比约为 100 倍").length - 1).toBe(1);
    assertStrictMonitorClean();
  });

  it("Journey H: liveStatusHint stays visible during tool-arg streaming & completed reasoning, and hides redundant「协同处理」when subagent cards are live", async () => {
    const { chat, stream, el } = await mountLiveChat();

    stream.handleEvent(ev("run.state", { state: "running", phase: "llm", iteration: 0 }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_h_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "调研 TIMP1 并写入报告",
          message_index: 0,
        },
      }),
    );
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");

    // 1) Reasoning streams then completes BEFORE any text (no live agent turn yet):
    //    thinking trace collapses and tool-arg loading hint MUST appear right underneath.
    stream.handleEvent(ev("item.delta", { item_id: "msg_h_a1", channel: "reasoning", delta: "先检索再写报告", done: false }));
    await nextTick();
    expect(el.querySelector(".thinking-hint")).toBeNull();

    stream.handleEvent(ev("item.delta", { item_id: "msg_h_a1", channel: "reasoning", delta: "", done: true }));
    stream.handleEvent(ev("run.state", { state: "running", phase: "tools", iteration: 0, tool_name: "file_write" }));
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("写入文件");

    // 2) Prefix text streams then closes (done=true) as model transitions to streaming delegate args:
    //    inFlightStreamId clears and loading cue shows「正在思考」(never dead silence, never「协同处理」).
    stream.handleEvent(ev("item.delta", { item_id: "msg_h_a1", channel: "text", delta: "我现在开始并行检索。", done: false }));
    await nextTick();
    expect(el.querySelector(".thinking-hint")).toBeNull();

    stream.handleEvent(ev("item.delta", { item_id: "msg_h_a1", channel: "text", delta: "", done: true }));
    stream.handleEvent(ev("run.state", { state: "running", phase: "tools", iteration: 0, tool_name: "delegate" }));
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");

    // 3) Hidden/UI-surface tools (`todo_write`, `ask_user`, `chat_ui`, `tool_call`)
    //    NEVER expose raw「调用 ask_user」/「调用 todo_write」and never blank out liveStatusHint.
    for (const silentTool of ["todo_write", "ask_user", "chat_ui", "tool_call"]) {
      stream.handleEvent(
        ev("run.state", { state: "running", phase: "tools", iteration: 0, tool_name: silentTool }),
      );
      await nextTick();
      expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");
      expect(el.textContent).not.toContain(`调用 ${silentTool}`);
    }

    stream.handleEvent(
      ev("item.started", {
        item_id: "msg_h_todo_tc",
        message_type: "tool_call",
        display_style: "tool_call",
        tool_name: "todo_write",
        tool_call_id: "call_todo_1",
        display_content: "update todos",
      }),
    );
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");

    stream.handleEvent(
      ev("run.state", { state: "waiting_subagents", phase: "waiting_subagents", iteration: 0 }),
    );
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");

    // 4) Subagent launches and enters running state; main agent waits in `waiting_subagents`.
    //    Live SubagentRunCard provides the animated loading cue — redundant「协同处理」must NOT show.
    stream.handleEvent(
      ev(
        "run.state",
        { state: "running", agent_id: "genomics-expert", agent_name: "基因组学专家" },
        {
          session_id: "web_sub_run_h1",
          root_session_id: SESSION_ID,
          run_id: "run_h1",
        },
      ),
    );
    await nextTick();
    const card = el.querySelector<HTMLElement>(".subagent-card--live");
    expect(card).not.toBeNull();
    expect(card?.querySelector(".subagent-sq-loader")).not.toBeNull();
    expect(el.querySelector(".thinking-hint")).toBeNull();

    // 5) Main agent wakes up to synthesize (phase="llm") while subagent is still running ->「正在思考」resumes.
    stream.handleEvent(ev("run.state", { state: "running", phase: "llm", iteration: 1 }));
    await nextTick();
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("正在思考");

    stream.handleEvent(ev("run.state", { state: "done" }));
    await nextTick();
    expect(chat.querying).toBe(false);
    assertStrictMonitorClean();
  });

  it("Journey I: Round 2+ thinking trace stays visible while tool args stream and failed subagent cards keep their live preview", async () => {
    const { stream, el } = await mountLiveChat();

    stream.handleEvent(ev("run.state", { state: "running", phase: "llm", iteration: 0 }));
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_i_u1",
          session_id: SESSION_ID,
          message_type: "user_input",
          display_content: "查完再写文件",
          message_index: 0,
        },
      }),
    );
    // Round 1 completes a tool result so the live agent turn already exists.
    stream.handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_i_tr1",
          session_id: SESSION_ID,
          message_type: "tool_result",
          tool_name: "web_search",
          tool_call_id: "call_i_1",
          display_content: "found 3 entries",
          message_index: 1,
        },
      }),
    );
    await nextTick();

    // Round 2 streams reasoning, then closes reasoning early when tool-arg streaming begins
    // (no Round 2 assistant text yet -> hostIndex === -1). Thinking trace must stay mounted (folded), not vanish.
    stream.handleEvent(
      ev("item.delta", { item_id: "msg_i_r2", channel: "reasoning", delta: "准备写入总结文件", done: false }),
    );
    await nextTick();
    expect(el.querySelectorAll(".trace-title").length).toBeGreaterThanOrEqual(2);
    expect(el.textContent).toContain("准备写入总结文件");

    stream.handleEvent(
      ev("item.delta", { item_id: "msg_i_r2", channel: "reasoning", delta: "", done: true }),
    );
    stream.handleEvent(
      ev("run.state", { state: "running", phase: "tools", iteration: 1, tool_name: "file_write" }),
    );
    await nextTick();
    const titles = Array.from(el.querySelectorAll(".trace-title")).map((n) => n.textContent?.trim());
    expect(titles).toContain("思考");
    expect(el.querySelector(".thinking-hint")?.textContent?.trim()).toBe("写入文件");

    // Failed subagent card keeps its last-step / error preview (parity with F5 history projection).
    stream.handleEvent(
      ev(
        "run.state",
        { state: "running", agent_id: "genomics-expert", agent_name: "基因组学专家" },
        { session_id: "web_sub_run_i_fail", root_session_id: SESSION_ID, run_id: "run_i_fail" },
      ),
    );
    stream.handleEvent(
      ev(
        "item.completed",
        {
          item: {
            id: "sub_err_1",
            session_id: "web_sub_run_i_fail",
            message_type: "system",
            display_content: "upstream timeout",
            is_error: true,
          },
        },
        { session_id: "web_sub_run_i_fail", root_session_id: SESSION_ID, run_id: "run_i_fail" },
      ),
    );
    stream.handleEvent(
      ev(
        "run.state",
        { state: "failed", agent_id: "genomics-expert", agent_name: "基因组学专家" },
        { session_id: "web_sub_run_i_fail", root_session_id: SESSION_ID, run_id: "run_i_fail" },
      ),
    );
    await nextTick();
    const failedCard = el.querySelector<HTMLElement>('.subagent-card[data-state="failed"]');
    expect(failedCard).not.toBeNull();
    expect(failedCard?.textContent).toContain("upstream timeout");

    stream.handleEvent(ev("run.state", { state: "done" }));
    await nextTick();
    assertStrictMonitorClean();
  });
});
