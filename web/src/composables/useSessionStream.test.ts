import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  finalizeDanglingSubagentRuns,
  streamErrorText,
  useChatEvents,
  useSessionStream,
} from "@/composables/useSessionStream";
import { toastItems, useToast } from "@/composables/useToast";
import { __resetLocaleForTests, setLocalePreference, t } from "@/i18n";
import { createSseClient } from "@/lib/sseClient";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import type { StreamEvent, StreamEventType } from "@/types/stream";

let seqCounter = 1;

function ev(
  type: StreamEventType,
  payload: Record<string, unknown>,
  opts?: {
    event_id?: string;
    session_id?: string;
    root_session_id?: string;
    run_id?: string;
    parent_tool_call_id?: string;
  },
): StreamEvent {
  const seq = seqCounter++;
  return {
    seq,
    event_id: opts?.event_id ?? `ev_${seq}`,
    type,
    timestamp: new Date().toISOString(),
    session_id: opts?.session_id ?? "web_test",
    root_session_id: opts?.root_session_id ?? "web_test",
    ...(opts?.run_id ? { run_id: opts.run_id } : {}),
    ...(opts?.parent_tool_call_id ? { parent_tool_call_id: opts.parent_tool_call_id } : {}),
    payload,
  };
}

function makeSseResponse(chunks: string[], keepOpen = false): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      if (!keepOpen) controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("useChatEvents", () => {
  beforeEach(() => {
    seqCounter = 1;
    setActivePinia(createPinia());
    const chat = useChatStore();
    chat.setChatId("web_test");
  });

  it("streams text on canonical item_id and deduplicates repeated item.completed", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();

    handleEvent(ev("run.state", { state: "running" }));
    handleEvent(ev("item.started", { item_id: "msg_canonical123", message_type: "assistant_response" }));
    handleEvent(
      ev("item.delta", {
        item_id: "msg_canonical123",
        channel: "text",
        delta: "Hello Atlas",
        done: false,
      }),
    );
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_canonical123",
          session_id: "web_test",
          message_type: "assistant_response",
          display_content: "Hello Atlas",
          message_index: 1,
        },
      }),
    );
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_canonical123",
          session_id: "web_test",
          message_type: "assistant_response",
          display_content: "Hello Atlas",
          message_index: 1,
        },
      }),
    );

    const assistants = chat.messages.filter((item) => item.message_type === "assistant_response");
    expect(assistants).toHaveLength(1);
    expect(assistants[0].id).toBe("msg_canonical123");
  });

  it("replaces the optimistic question with the broadcast user message (ASST-3)", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();
    chat.appendMessage({
      id: "msg_question0001",
      session_id: "web_test",
      message_type: "user_input",
      display_content: "hi",
    });

    handleEvent(ev("run.state", { state: "running" }));
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_question0001",
          session_id: "web_test",
          message_type: "user_input",
          display_content: "hi",
          message_index: 4,
        },
      }),
    );

    const questions = chat.messages.filter((item) => item.message_type === "user_input");
    expect(questions).toHaveLength(1);
    expect(questions[0].message_index).toBe(4);
  });

  it("shows another device's question without touching the live stream", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();

    handleEvent(ev("run.state", { state: "running" }));
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_remotequery1",
          session_id: "web_test",
          message_type: "user_input",
          display_content: "from phone",
        },
      }),
    );
    handleEvent(
      ev("item.delta", {
        item_id: "msg_ans_remote",
        channel: "text",
        delta: "answer",
        done: false,
      }),
    );

    expect(chat.messages.map((item) => item.message_type)).toEqual([
      "user_input",
      "assistant_response",
    ]);
    expect(chat.messages[0].display_content).toBe("from phone");
  });

  it("non-fatal session notice never clears querying or pending permissions", () => {
    const { handleEvent, pendingPermission } = useChatEvents();
    const chat = useChatStore();

    handleEvent(ev("run.state", { state: "running" }));
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_keep",
        status: "pending",
        request: {
          request_id: "perm_keep",
          tool_name: "bash",
          operation: "execute",
          parameters: {},
          timeout_seconds: 60,
        },
      }),
    );

    handleEvent(
      ev("notice", {
        level: "warning",
        code: "model_fallback",
        message: "Switched to fallback model",
      }),
    );

    expect(chat.querying).toBe(true);
    expect(pendingPermission.value?.request_id).toBe("perm_keep");
    expect(chat.messages.at(-1)?.message_type).toBe("system");
    expect(chat.messages.at(-1)?.is_error).toBe(false);
  });

  it("ignores global notices with empty session_id (handled by useUserEvents)", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();

    handleEvent(
      ev(
        "notice",
        { level: "info", code: "maintenance", message: "Global alert" },
        { session_id: "", root_session_id: "" },
      ),
    );
    expect(chat.messages).toHaveLength(0);
  });

  it("stream.snapshot converges stale querying/cancelling until run.state confirms live run", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();
    chat.setQuerying(true);
    chat.setCancelling(true);

    handleEvent(ev("stream.snapshot", { snapshot_seq: 1, messages: [], querying: false }));
    expect(chat.querying).toBe(false);
    expect(chat.cancelling).toBe(false);

    handleEvent(ev("run.state", { state: "running" }));
    expect(chat.querying).toBe(true);
    expect(chat.cancelling).toBe(false);
  });

  it("drops a pending permission card when the open session changes", async () => {
    const { handleEvent, pendingPermission } = useChatEvents();
    const chat = useChatStore();

    handleEvent(
      ev("permission.updated", {
        request_id: "perm_hpc_1",
        status: "pending",
        request: {
          request_id: "perm_hpc_1",
          tool_name: "hpc_submit",
          operation: "execute",
          parameters: {},
          timeout_seconds: 30,
        },
      }),
    );
    expect(pendingPermission.value?.tool_name).toBe("hpc_submit");

    chat.setChatId("web_other");
    await nextTick();

    expect(pendingPermission.value).toBeNull();
  });

  it("closes a card answered on another device but keeps its own answer on screen", () => {
    const { handleEvent, pendingPermission, notePermissionAnswered } = useChatEvents();
    const pending = (id: string) =>
      ev("permission.updated", {
        request_id: id,
        status: "pending",
        request: {
          request_id: id,
          tool_name: "bash",
          operation: "execute",
          parameters: {},
          timeout_seconds: 60,
        },
      });

    handleEvent(pending("perm_remote"));
    handleEvent(ev("permission.updated", { request_id: "perm_other", status: "resolved", decision: true }));
    expect(pendingPermission.value?.request_id).toBe("perm_remote");
    handleEvent(ev("permission.updated", { request_id: "perm_remote", status: "resolved", decision: true }));
    expect(pendingPermission.value).toBeNull();

    handleEvent(pending("perm_local"));
    notePermissionAnswered("perm_local");
    handleEvent(ev("permission.updated", { request_id: "perm_local", status: "resolved", decision: false }));
    expect(pendingPermission.value?.request_id).toBe("perm_local");
  });

  it("queues concurrent subagent permission requests in FIFO order without overwriting", () => {
    const { handleEvent, pendingPermission, pendingPermissions } = useChatEvents();
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_sub_1",
        status: "pending",
        request: {
          request_id: "perm_sub_1",
          tool_name: "bash",
          operation: "execute",
          parameters: { command: "ls" },
          timeout_seconds: 60,
          agent_id: "explore",
          agent_name: "Explore",
          run_id: "run_1",
        },
      }),
    );
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_sub_2",
        status: "pending",
        request: {
          request_id: "perm_sub_2",
          tool_name: "file_write",
          operation: "execute",
          parameters: { path: "/workspace/a.txt" },
          timeout_seconds: 60,
          agent_id: "reviewer",
          agent_name: "Reviewer",
          run_id: "run_2",
        },
      }),
    );

    expect(pendingPermissions.value).toHaveLength(2);
    expect(pendingPermission.value?.request_id).toBe("perm_sub_1");
    expect(pendingPermission.value?.agent_name).toBe("Explore");

    handleEvent(ev("permission.updated", { request_id: "perm_sub_1", status: "resolved", decision: true }));
    expect(pendingPermissions.value).toHaveLength(1);
    expect(pendingPermission.value?.request_id).toBe("perm_sub_2");
    expect(pendingPermission.value?.agent_name).toBe("Reviewer");

    handleEvent(ev("permission.updated", { request_id: "perm_sub_2", status: "resolved", decision: false }));
    expect(pendingPermission.value).toBeNull();
  });

  it("clears permission queue on terminal run.state and stream.snapshot, and evicts timed-out non-head items", () => {
    let clearedCount = 0;
    const timedOutIds: string[] = [];
    const { handleEvent, pendingPermission, pendingPermissions, clearPermissions, notePermissionAnswered } =
      useChatEvents({
        onPermissionTimeout: (id) => timedOutIds.push(id),
        onPermissionsCleared: () => {
          clearedCount += 1;
        },
      });

    const t0 = Date.now() - 25_000;
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_q1",
        status: "pending",
        request: {
          request_id: "perm_q1",
          tool_name: "bash",
          operation: "execute",
          parameters: {},
          timeout_seconds: 60,
          received_at_ms: t0,
        },
      }),
    );
    // Replayed full-60s frame must never extend the original deadline.
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_q1",
        status: "pending",
        request: {
          request_id: "perm_q1",
          tool_name: "bash",
          operation: "execute",
          parameters: {},
          timeout_seconds: 60,
          received_at_ms: Date.now(),
        },
      }),
    );
    expect(pendingPermission.value?.received_at_ms).toBe(t0);

    handleEvent(
      ev("permission.updated", {
        request_id: "perm_q2",
        status: "pending",
        request: {
          request_id: "perm_q2",
          tool_name: "file_write",
          operation: "execute",
          parameters: {},
          timeout_seconds: 60,
        },
      }),
    );
    expect(pendingPermissions.value).toHaveLength(2);

    // Non-head timeout evicts immediately.
    handleEvent(ev("permission.updated", { request_id: "perm_q2", status: "timed_out" }));
    expect(pendingPermissions.value.map((p) => p.request_id)).toEqual(["perm_q1"]);

    // Head timeout keeps mounted with timed_out=true and clears answeredPermissionIds.
    notePermissionAnswered("perm_q1");
    handleEvent(ev("permission.updated", { request_id: "perm_q1", status: "timed_out" }));
    expect(pendingPermission.value?.timed_out).toBe(true);
    expect(timedOutIds).toEqual(["perm_q1"]);

    // stream.snapshot clears stale queue and hydrates authoritative pending_permissions.
    handleEvent(
      ev("stream.snapshot", {
        snapshot_seq: 5,
        messages: [],
        querying: true,
        pending_permissions: [
          {
            request_id: "perm_fresh",
            tool_name: "bash",
            operation: "execute",
            parameters: {},
            timeout_seconds: 60,
          },
        ],
      }),
    );
    expect(pendingPermissions.value.map((p) => p.request_id)).toEqual(["perm_fresh"]);
    expect(clearedCount).toBe(1);

    // Terminal run.state clears queue cleanly.
    handleEvent(ev("run.state", { state: "done" }));
    expect(pendingPermission.value).toBeNull();
    expect(clearedCount).toBe(2);

    // Manual clearPermissions empties queue.
    clearPermissions();
    expect(clearedCount).toBe(3);
  });

  it("isolates subagent events strictly into chat.subagentRuns without polluting chat.messages[]", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();

    handleEvent(
      ev(
        "run.state",
        {
          state: "running",
          agent_id: "clinical-literature-expert",
          agent_name: "临床与文献情报专家",
        },
        {
          session_id: "web_sub_run_tools",
          root_session_id: "web_test",
          run_id: "run_tools",
        },
      ),
    );
    expect(chat.querying).toBe(true);

    handleEvent(
      ev(
        "item.completed",
        {
          item: {
            id: "msg_tool_call_1",
            session_id: "web_sub_run_tools",
            message_type: "tool_call",
            display_content: "pubmed_search",
            tool_name: "pubmed_search",
            display_style: "tool_call",
          },
        },
        {
          session_id: "web_sub_run_tools",
          root_session_id: "web_test",
          run_id: "run_tools",
        },
      ),
    );

    handleEvent(
      ev(
        "item.completed",
        {
          item: {
            id: "w1",
            session_id: "web_sub_run_tools",
            message_type: "assistant_response",
            display_content: "EGFR is a kinase",
            data: { reasoning_content: "search Open Targets first" },
          },
        },
        {
          session_id: "web_sub_run_tools",
          root_session_id: "web_test",
          run_id: "run_tools",
        },
      ),
    );

    // Main message list MUST remain completely untouched!
    expect(chat.messages).toHaveLength(0);

    const run = chat.subagentRuns["run_tools"];
    expect(run).toBeDefined();
    expect(run?.agentId).toBe("clinical-literature-expert");
    expect(run?.agentName).toBe("临床与文献情报专家");
    expect(run?.messages.map((m) => m.id)).toEqual(["msg_tool_call_1", "w1"]);
    expect(run?.messages[1]?.data).toEqual({ reasoning_content: "search Open Targets first" });
    expect(run?.output).toBe("EGFR is a kinase");

    // Ending subagent does NOT unlock main querying until parent run.state is terminal!
    handleEvent(
      ev(
        "run.state",
        { state: "done", agent_id: "clinical-literature-expert", output: "EGFR is a kinase" },
        {
          session_id: "web_sub_run_tools",
          root_session_id: "web_test",
          run_id: "run_tools",
        },
      ),
    );
    expect(chat.querying).toBe(true);
    expect(chat.subagentRuns["run_tools"]?.status).toBe("succeeded");

    handleEvent(ev("run.state", { state: "done" }));
    expect(chat.querying).toBe(false);
  });

  it("closes dangling running subagent runs on terminal main run.state", () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();

    handleEvent(
      ev(
        "run.state",
        { state: "running", agent_id: "target-discovery-expert" },
        {
          session_id: "web_sub_run_open",
          root_session_id: "web_test",
          run_id: "run_open",
        },
      ),
    );
    expect(chat.subagentRuns["run_open"]?.status).toBe("running");

    handleEvent(ev("run.state", { state: "cancelled" }));
    expect(chat.querying).toBe(false);
    expect(chat.subagentRuns["run_open"]?.status).toBe("cancelled");

    // Helper remains idempotent on already terminal runs.
    chat.upsertSubagentRun({ runId: "run_done", status: "succeeded", agentId: "worker" });
    finalizeDanglingSubagentRuns(chat);
    expect(chat.subagentRuns["run_done"]?.status).toBe("succeeded");
  });

  it("handles turn.replaced cleanly and keeps replacePending across old cancelled run.state", () => {
    const { handleEvent, pendingPermission } = useChatEvents();
    const chat = useChatStore();

    handleEvent(ev("run.state", { state: "running" }));
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_u1",
          session_id: "web_test",
          message_type: "user_input",
          display_content: "sleep 60",
        },
      }),
    );
    handleEvent(
      ev("item.delta", {
        item_id: "msg_a1_draft",
        channel: "text",
        delta: "旧回复",
        done: false,
      }),
    );
    handleEvent(
      ev("permission.updated", {
        request_id: "perm_old",
        status: "pending",
        request: {
          request_id: "perm_old",
          tool_name: "enter_plan_mode",
          operation: "switch",
          parameters: {},
          timeout_seconds: 30,
        },
      }),
    );

    chat.beginReplaceTurn();

    // Cancelled old turn emits run.state(cancelled): must NOT fail replacePending or unlock querying!
    handleEvent(ev("run.state", { state: "cancelled" }));
    expect(chat.replacePending).toBe(true);
    expect(chat.replaceFailTick).toBe(0);
    expect(chat.querying).toBe(true);

    // turn.replaced prunes old turn + in-flight stream and inserts new user message.
    handleEvent(
      ev("turn.replaced", {
        replaces_message_id: "msg_u1",
        removed_message_ids: ["msg_u1"],
        user_message: {
          id: "msg_u2",
          session_id: "web_test",
          message_type: "user_input",
          display_content: "edited",
        },
      }),
    );
    expect(chat.replacePending).toBe(false);
    expect(chat.replaceFailTick).toBe(0);
    expect(chat.querying).toBe(true);
    expect(pendingPermission.value).toBeNull();
    expect(chat.messages.map((m) => m.id)).toEqual(["msg_u2"]);

    handleEvent(ev("run.state", { state: "done" }));
    expect(chat.querying).toBe(false);
  });

  it("shows a toast when turn.replaced cancels jobs and stays silent when none cancelled", () => {
    const toast = useToast();
    try {
      while (toastItems().length) toast.dismiss(toastItems()[0].id);

      const { handleEvent } = useChatEvents();
      const chat = useChatStore();
      chat.setChatId("web_test");

      handleEvent(
        ev("turn.replaced", {
          replaces_message_id: "msg_u1",
          removed_message_ids: ["msg_u1"],
          cancelled_jobs: [],
          cancel_failures: [],
          user_message: {
            id: "msg_u2",
            session_id: "web_test",
            message_type: "user_input",
            display_content: "edited",
          },
        }),
      );
      expect(toastItems()).toHaveLength(0);

      handleEvent(
        ev("turn.replaced", {
          replaces_message_id: "msg_u2",
          removed_message_ids: ["msg_u2"],
          cancelled_jobs: [
            { job_id: "job_hpc_1", kind: "hpc" },
            { job_id: "job_bash_1", kind: "sandbox" },
          ],
          cancel_failures: [],
          user_message: {
            id: "msg_u3",
            session_id: "web_test",
            message_type: "user_input",
            display_content: "edited again",
          },
        }),
      );
      expect(toastItems()).toHaveLength(1);
      expect(toastItems()[0]?.title).toBe(t("chat.replaceTurn.cancelledJobs", { count: 2 }));
    } finally {
      while (toastItems().length) toast.dismiss(toastItems()[0].id);
    }
  });

  it("handles reasoning channel, text transition, multi-round reset, and run.state status/callbacks", () => {
    let donePayload: Record<string, unknown> | null = null;
    const titles: string[] = [];
    const completedItems: string[] = [];
    const sessionUpdates: Record<string, unknown>[] = [];
    const authErrors: string[] = [];
    const { handleEvent } = useChatEvents({
      onQueryDone: (p) => {
        donePayload = p;
      },
      onSessionTitleUpdated: (p) => {
        if (p.title) titles.push(p.title);
      },
      onItemCompleted: (item) => completedItems.push(item.id),
      onSessionUpdated: (p) => sessionUpdates.push(p as Record<string, unknown>),
      onAuthInvalid: (reason) => authErrors.push(reason || ""),
    });
    const chat = useChatStore();

    handleEvent(ev("run.state", { state: "running", phase: "tools", iteration: 1, tool_name: "file_write" }));
    expect(chat.queryStatus).toEqual({ phase: "tools", iteration: 1, toolName: "file_write" });

    // waiting_subagents keeps turn active without leaking a fake tool_name.
    handleEvent(ev("run.state", { state: "waiting_subagents", phase: "waiting_subagents", iteration: 1 }));
    expect(chat.querying).toBe(true);
    expect(chat.queryStatus).toEqual({ phase: "waiting_subagents", iteration: 1, toolName: "" });

    handleEvent(ev("item.delta", { item_id: "msg_r1", channel: "reasoning", delta: "plan A", done: false }));
    expect(chat.streamingReasoning).toBe("plan A");
    expect(chat.streamingReasoningDone).toBe(false);

    // Starting text automatically marks reasoning done.
    handleEvent(ev("item.delta", { item_id: "msg_r1", channel: "text", delta: "draft", done: true }));
    expect(chat.streamingReasoningDone).toBe(true);
    expect(chat.inFlightStreamId).toBeNull();

    // New round starts fresh reasoning buffer.
    handleEvent(ev("item.delta", { item_id: "msg_r2", channel: "reasoning", delta: "plan B", done: false }));
    expect(chat.streamingReasoning).toBe("plan B");
    expect(chat.streamingReasoningDone).toBe(false);

    // Canonical item.completed + session.updated replace legacy ui.action RPC.
    handleEvent(
      ev("item.completed", {
        item: {
          id: "msg_todo_1",
          session_id: "web_test",
          message_type: "tool_result",
          tool_name: "todo_write",
          display_content: "updated 1 todo",
          data: { todos: [{ id: "t1", title: "step 1", status: "in_progress" }] },
        },
      }),
    );
    expect(completedItems).toEqual(["msg_todo_1"]);

    handleEvent(
      ev("session.updated", {
        title: "TIMP-1 Analysis",
        mounted_mcp: [{ slug: "pubmed", name: "PubMed", tool_count: 2 }],
        job: { job_id: "job_1", state: "running" },
        workspace_paths: ["/workspace/jobs/job_1/job.log"],
      }),
    );
    expect(titles).toEqual(["TIMP-1 Analysis"]);
    expect(chat.mountedMcp).toHaveLength(1);
    expect(sessionUpdates).toHaveLength(1);
    expect(sessionUpdates[0].job).toEqual({ job_id: "job_1", state: "running" });

    handleEvent(ev("run.state", { state: "done" }));
    expect(chat.streamingReasoning).toBe("");
    expect(donePayload).toEqual({ state: "done" });

    // Terminal account_disabled error triggers auth invalidation.
    handleEvent(
      ev("run.state", {
        state: "failed",
        error: { code: "account_disabled", message: "account disabled" },
      }),
    );
    expect(authErrors).toEqual(["account_disabled"]);
  });
});

describe("streamErrorText (I18N-5)", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("renders known backend codes from the dictionary and falls back for unknown codes", () => {
    setLocalePreference("en-US");
    expect(streamErrorText({ code: "query_failed", message: "query failed" })).toBe(
      t("common.error.ws.query_failed"),
    );
    expect(streamErrorText({ code: "account_disabled", message: "turn aborted" })).toBe(
      t("common.error.ws.account_disabled"),
    );
    setLocalePreference("zh-CN");
    expect(streamErrorText({ code: "project_access_revoked", message: "turn aborted" })).toBe(
      t("common.error.ws.project_access_revoked"),
    );
    expect(streamErrorText({ code: "brand_new_code", message: "raw backend text" })).toBe(
      "raw backend text",
    );
    expect(streamErrorText({})).toBe(t("common.error.generic"));
  });

  it("localizes no_llm_credentials and credential hints without leaking env or stale Settings UI", () => {
    for (const loc of ["zh-CN", "en-US"] as const) {
      setLocalePreference(loc);
      const texts = [
        streamErrorText({ code: "no_llm_credentials", message: "no LLM credentials configured" }),
        streamErrorText({ code: "no_model_available", message: "no model" }),
        t("chat.session.missingCredentialsPanel"),
        t("chat.session.missingCredentialsPortal"),
        t("chat.model.noCredentials"),
      ];
      for (const text of texts) {
        expect(text).not.toMatch(/\.env|OPENAI_API_KEY|ATLAS_LLM_|右上角|左下角|top right|bottom left/i);
      }
      if (loc === "zh-CN") {
        expect(texts[0]).toContain("模型 → 配置个人模型");
        expect(texts[3]).toContain("模型 → 配置个人模型");
      } else {
        expect(texts[0]).toContain("Models → Configure personal models");
        expect(texts[3]).toContain("Models → Configure personal models");
      }
    }
  });
});

describe("createSseClient", () => {
  const OriginalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.fetch = OriginalFetch;
  });

  it("parses chunked UTF-8 SSE frames, ignores keepalive comments, and sends Last-Event-ID on reconnect", async () => {
    const received: StreamEvent[] = [];
    const seenHeaders: Record<string, string>[] = [];
    let callCount = 0;

    globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      callCount += 1;
      seenHeaders.push((init?.headers as Record<string, string>) ?? {});
      if (callCount === 1) {
        const snap = JSON.stringify(
          ev("stream.snapshot", { snapshot_seq: 7, messages: [], querying: false }),
        );
        const delta = JSON.stringify(
          ev("item.delta", { item_id: "msg_1", channel: "text", delta: "你好世界", done: false }),
        );
        // Split across multiple chunks + keepalive comment + CRLF
        return makeSseResponse([
          ": keepalive\r\n\r\n",
          `id: 7\ndata: ${snap.slice(0, 20)}`,
          `${snap.slice(20)}\n\n`,
          `id: 8\nevent: item.delta\ndata: ${delta}\n\n`,
        ]);
      }
      return makeSseResponse([], true);
    }) as unknown as typeof fetch;

    const handle = createSseClient({
      url: "/api/sessions/web_test/events",
      headers: () => ({ Authorization: "Bearer tok" }),
      reconnectBaseMs: 500,
      onEvent: (event) => received.push(event),
    });

    await vi.advanceTimersByTimeAsync(10);
    expect(received).toHaveLength(2);
    expect(received[0].type).toBe("stream.snapshot");
    expect((received[1].payload as { delta: string }).delta).toBe("你好世界");
    expect(handle.lastEventId()).toBe("8");

    // Clean EOF triggers reconnect with Last-Event-ID: 8
    await vi.advanceTimersByTimeAsync(600);
    expect(callCount).toBe(2);
    expect(seenHeaders[1]?.["Last-Event-ID"]).toBe("8");
    expect(seenHeaders[1]?.Authorization).toBe("Bearer tok");
    handle.close();
  });

  it("resets Last-Event-ID cursor to null when server restart returns stream.snapshot(snapshot_seq=0)", async () => {
    const seenHeaders: Record<string, string>[] = [];
    let callCount = 0;

    globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      callCount += 1;
      seenHeaders.push((init?.headers as Record<string, string>) ?? {});
      if (callCount === 1) {
        const delta = JSON.stringify(
          ev("item.delta", { item_id: "msg_1", channel: "text", delta: "hi", done: false }),
        );
        return makeSseResponse([`id: 10\nevent: item.delta\ndata: ${delta}\n\n`]);
      }
      if (callCount === 2) {
        // Server restarted -> seq reset to 0 -> returns stream.snapshot with snapshot_seq: 0
        const snap = JSON.stringify(
          ev("stream.snapshot", { snapshot_seq: 0, messages: [], querying: false }),
        );
        return makeSseResponse([`event: stream.snapshot\ndata: ${snap}\n\n`]);
      }
      return makeSseResponse([], true);
    }) as unknown as typeof fetch;

    const handle = createSseClient({
      url: "/api/sessions/web_test/events",
      reconnectBaseMs: 200,
      onEvent: () => {},
    });

    await vi.advanceTimersByTimeAsync(10);
    expect(handle.lastEventId()).toBe("10");

    // First reconnect sends Last-Event-ID: 10, receives snapshot_seq=0 -> cursor resets to null!
    await vi.advanceTimersByTimeAsync(250);
    expect(seenHeaders[1]?.["Last-Event-ID"]).toBe("10");
    expect(handle.lastEventId()).toBeNull();

    // Next reconnect omits stale Last-Event-ID header.
    await vi.advanceTimersByTimeAsync(250);
    expect(callCount).toBe(3);
    expect(seenHeaders[2]?.["Last-Event-ID"]).toBeUndefined();
    handle.close();
  });

  it("preserves epoch-qualified SSE id from stream.snapshot on reconnect", async () => {
    const seenHeaders: Record<string, string>[] = [];
    let callCount = 0;

    globalThis.fetch = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      callCount += 1;
      seenHeaders.push((init?.headers as Record<string, string>) ?? {});
      if (callCount === 1) {
        const snap = JSON.stringify(
          ev("stream.snapshot", { snapshot_seq: 7, messages: [], querying: false }),
        );
        return makeSseResponse([`id: a1b2c3d4:7\nevent: stream.snapshot\ndata: ${snap}\n\n`]);
      }
      return makeSseResponse([], true);
    }) as unknown as typeof fetch;

    const handle = createSseClient({
      url: "/api/sessions/web_test/events",
      reconnectBaseMs: 200,
      onEvent: () => {},
    });

    await vi.advanceTimersByTimeAsync(10);
    expect(handle.lastEventId()).toBe("a1b2c3d4:7");
    await vi.advanceTimersByTimeAsync(250);
    expect(seenHeaders[1]?.["Last-Event-ID"]).toBe("a1b2c3d4:7");
    handle.close();
  });

  it("stops reconnecting when onStatusError returns true (e.g. HTTP 401/404)", async () => {
    let statusSeen = 0;
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ detail: { code: "unauthorized" } }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const handle = createSseClient({
      url: "/api/sessions/web_test/events",
      reconnectBaseMs: 100,
      onEvent: () => {},
      onStatusError: (status) => {
        statusSeen = status;
        return true;
      },
    });

    await vi.advanceTimersByTimeAsync(2_000);
    expect(statusSeen).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    handle.close();
  });

  it("aborts and reconnects when idle watchdog fires without keepalive", async () => {
    let aborts = 0;
    let calls = 0;
    globalThis.fetch = vi.fn((_url: RequestInfo | URL, init?: RequestInit) => {
      calls += 1;
      const signal = init?.signal;
      return Promise.resolve(
        new Response(
          new ReadableStream({
            start(controller) {
              signal?.addEventListener("abort", () => {
                aborts += 1;
                try {
                  controller.error(new DOMException("Aborted", "AbortError"));
                } catch {
                  /* already closed */
                }
              });
            },
          }),
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        ),
      );
    }) as unknown as typeof fetch;

    const handle = createSseClient({
      url: "/api/sessions/web_test/events",
      idleTimeoutMs: 1_000,
      reconnectBaseMs: 200,
      onEvent: () => {},
    });

    await vi.advanceTimersByTimeAsync(1_050);
    expect(aborts).toBe(1);
    await vi.advanceTimersByTimeAsync(250);
    expect(calls).toBe(2);
    handle.close();
  });
});

describe("useSessionStream lifecycle & cancelQuery", () => {
  const OriginalFetch = globalThis.fetch;

  beforeEach(() => {
    seqCounter = 1;
    vi.useFakeTimers();
    setActivePinia(createPinia());
    const auth = useAuthStore();
    auth.authSessionId = "auth_test_session";
    const chat = useChatStore();
    chat.setChatId("web_canceltest");
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.fetch = OriginalFetch;
  });

  it("classifies HTTP 401 and 404 SSE status errors cleanly", async () => {
    let authInvalidReason: string | undefined;
    let sessionInvalidCount = 0;

    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify({ detail: { code: "session_expired" } }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    ) as unknown as typeof fetch;

    const stream1 = useSessionStream({
      onEvent: () => {},
      onAuthInvalid: (reason) => {
        authInvalidReason = reason;
      },
    });
    stream1.connect();
    await vi.advanceTimersByTimeAsync(10);
    expect(authInvalidReason).toBe("session_expired");
    stream1.disconnect();

    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify({ detail: { code: "not_found" } }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      }),
    ) as unknown as typeof fetch;

    const stream2 = useSessionStream({
      onEvent: () => {},
      onSessionInvalid: () => {
        sessionInvalidCount += 1;
      },
    });
    stream2.connect();
    await vi.advanceTimersByTimeAsync(10);
    expect(sessionInvalidCount).toBe(1);
    stream2.disconnect();
  });

  it("fast-unlocks querying when POST /cancel returns cancelled=false", async () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();
    chat.setQuerying(true);
    chat.upsertSubagentRun({ runId: "run_stale", status: "running", agentId: "worker" });

    globalThis.fetch = vi.fn(async () =>
      new Response(JSON.stringify({ cancelled: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ) as unknown as typeof fetch;

    const streamApi = useSessionStream({ onEvent: handleEvent });
    const ok = await streamApi.cancelQuery();
    expect(ok).toBe(true);
    expect(chat.querying).toBe(false);
    expect(chat.cancelling).toBe(false);
    expect(chat.subagentRuns["run_stale"]?.status).toBe("cancelled");
    streamApi.disconnect();
  });

  it("keeps querying=true and cancelling=true until terminal run.state when cancelled=true, and deduplicates clicks", async () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();
    chat.setQuerying(true);

    const cancelCalls: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      cancelCalls.push(String(input));
      return new Response(JSON.stringify({ cancelled: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as unknown as typeof fetch;

    const streamApi = useSessionStream({ onEvent: handleEvent });
    const p1 = streamApi.cancelQuery();
    const p2 = streamApi.cancelQuery();
    expect(await p1).toBe(true);
    expect(await p2).toBe(true);
    expect(cancelCalls).toHaveLength(1);
    expect(chat.querying).toBe(true);
    expect(chat.cancelling).toBe(true);

    handleEvent(ev("run.state", { state: "cancelled" }));
    expect(chat.querying).toBe(false);
    expect(chat.cancelling).toBe(false);
    streamApi.disconnect();
  });

  it("reconciles stalled cancel via /runtime: keeps busy if running, unlocks if idle, and ignores stale /runtime", async () => {
    const { handleEvent } = useChatEvents();
    const chat = useChatStore();
    const streamApi = useSessionStream({ onEvent: handleEvent });

    // Case 1: server still running after 5s -> keep querying=true, restore Stop button (cancelling=false)
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/cancel")) {
        return new Response(JSON.stringify({ cancelled: true }), { status: 200 });
      }
      return new Response(JSON.stringify({ activity: "running" }), { status: 200 });
    }) as unknown as typeof fetch;

    chat.setQuerying(true);
    await streamApi.cancelQuery();
    expect(chat.cancelling).toBe(true);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(chat.querying).toBe(true);
    expect(chat.cancelling).toBe(false);

    // Case 2: server idle (dropped terminal event) -> safely unlock
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/cancel")) {
        return new Response(JSON.stringify({ cancelled: true }), { status: 200 });
      }
      return new Response(JSON.stringify({ activity: "idle" }), { status: 200 });
    }) as unknown as typeof fetch;

    await streamApi.cancelQuery();
    expect(chat.cancelling).toBe(true);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(chat.querying).toBe(false);
    expect(chat.cancelling).toBe(false);

    // Case 3: stale /runtime response from Turn 1 must never unlock Turn 2
    let resolveStale!: (value: Response) => void;
    const stalePromise = new Promise<Response>((resolve) => {
      resolveStale = resolve;
    });
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/cancel")) {
        return new Response(JSON.stringify({ cancelled: true }), { status: 200 });
      }
      return await stalePromise;
    }) as unknown as typeof fetch;

    chat.setQuerying(true);
    await streamApi.cancelQuery();
    await vi.advanceTimersByTimeAsync(5_000);

    // Turn 1 finishes and Turn 2 starts & clicks Stop before stale /runtime resolves
    handleEvent(ev("run.state", { state: "done" }));
    handleEvent(ev("run.state", { state: "running" }));
    await streamApi.cancelQuery();
    expect(chat.querying).toBe(true);
    expect(chat.cancelling).toBe(true);

    resolveStale(new Response(JSON.stringify({ activity: "idle" }), { status: 200 }));
    await Promise.resolve();
    await Promise.resolve();
    expect(chat.querying).toBe(true);
    expect(chat.cancelling).toBe(true);
    streamApi.disconnect();
  });

  it("resets stale reasoning & fires query_started on phase=running even after optimistic querying, propagates subagent createdAt, and exposes reactive reconnecting", () => {
    const stateUpdates: Array<{ source: string; phase?: unknown }> = [];
    const { handleEvent } = useChatEvents({
      onStateUpdate: (payload, source) => {
        stateUpdates.push({ source, phase: payload.phase });
      },
    });
    const chat = useChatStore();
    const streamApi = useSessionStream({ onEvent: handleEvent });

    // Reactive reconnecting ref stays synced with store.
    expect(streamApi.reconnecting.value).toBe(false);
    chat.setReconnecting(true);
    expect(streamApi.reconnecting.value).toBe(true);
    chat.setReconnecting(false);

    // Optimistic submit sets querying=true before server run.state(phase="running") arrives.
    chat.applyItemDelta("msg_stale", "reasoning", "stale thought", true, "web_1");
    chat.setQuerying(true);
    handleEvent(ev("run.state", { state: "running", phase: "running" }));
    expect(chat.streamingReasoning).toBe("");
    expect(chat.streamingReasoningItemId).toBeNull();
    expect(stateUpdates).toContainEqual({ source: "query_started", phase: "running" });

    // Subagent run.state records event timestamp as createdAt for chronological turn anchoring.
    handleEvent({
      ...ev("run.state", { state: "running", agent_id: "genomics-expert" }),
      session_id: "web_sub_run_ts",
      root_session_id: "web_1",
      run_id: "run_ts",
      timestamp: "2026-12-10T10:00:00.000Z",
    });
    expect(chat.subagentRuns["run_ts"]?.createdAt).toBe("2026-12-10T10:00:00.000Z");
    streamApi.disconnect();
  });
});
