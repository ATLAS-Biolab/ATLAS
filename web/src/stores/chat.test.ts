import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import { useChatStore } from "@/stores/chat";
import type { DisplayMessage } from "@/types/message";

function assistant(id: string, content: string, messageIndex?: number): DisplayMessage {
  return {
    id,
    session_id: "web_test",
    message_type: "assistant_response",
    display_content: content,
    ...(messageIndex !== undefined ? { message_index: messageIndex } : {}),
  };
}

describe("useChatStore history sync", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.removeItem("chat_id");
  });

  it("starts unsynced when a stored chat id exists", () => {
    localStorage.setItem("chat_id", "web_existing");
    setActivePinia(createPinia());
    const chat = useChatStore();
    expect(chat.chatId).toBe("web_existing");
    expect(chat.historySynced).toBe(false);
  });

  it("does not write the shared chat_id while persistence is off (ASST-19)", () => {
    localStorage.setItem("chat_id", "web_project0001");
    setActivePinia(createPinia());
    const chat = useChatStore();
    chat.setMessages([assistant("msg_proj_1", "project reply")]);
    chat.setChatIdPersistence(false);
    chat.clearChatId();
    chat.setMessages([]);
    expect(chat.chatId).toBeNull();
    expect(chat.messages).toEqual([]);
    expect(localStorage.getItem("chat_id")).toBe("web_project0001");
    chat.setChatId("web_assistant01");
    expect(localStorage.getItem("chat_id")).toBe("web_project0001");
    chat.clearChatId();
    expect(localStorage.getItem("chat_id")).toBe("web_project0001");
    chat.setChatIdPersistence(true);
    expect(chat.chatId).toBe("web_project0001");
  });

  it("marks synced after clearChatId", () => {
    const chat = useChatStore();
    chat.setChatId("web_test");
    chat.setHistorySynced(false);
    chat.clearChatId();
    expect(chat.historySynced).toBe(true);
  });
});

describe("useChatStore canonical item streaming & subagent isolation", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("streams text on canonical item_id and completes in place with zero stream_* fakes", () => {
    const chat = useChatStore();
    chat.setChatId("web_test");
    chat.startItem({ item_id: "msg_final123456", message_type: "assistant_response" });
    expect(chat.messages).toHaveLength(0);
    expect(chat.inFlightStreamId).toBeNull();

    chat.applyItemDelta("msg_final123456", "text", "Hello", false);
    chat.applyItemDelta("msg_final123456", "text", " Atlas", false);

    expect(chat.messages).toHaveLength(1);
    expect(chat.messages[0].id).toBe("msg_final123456");
    expect(chat.messages[0].data?._streaming).toBe(true);
    expect(chat.inFlightStreamId).toBe("msg_final123456");

    chat.completeItem(assistant("msg_final123456", "Hello Atlas", 1));

    expect(chat.messages).toHaveLength(1);
    expect(chat.messages[0].id).toBe("msg_final123456");
    expect(chat.messages[0].display_content).toBe("Hello Atlas");
    expect(chat.messages[0].data?._streaming).toBeUndefined();
    expect(chat.inFlightStreamId).toBeNull();
  });

  it("keeps main assistant streaming clean when interleaved subagent updates arrive (web_05f0a87b02bf regression)", () => {
    const chat = useChatStore();
    chat.setChatId("web_05f0a87b02bf");
    chat.setQuerying(true);

    chat.startItem({ item_id: "msg_main_round1", message_type: "assistant_response" });
    chat.applyItemDelta("msg_main_round1", "text", "修正一：我的 2700-5400 倍是错的比较", false);

    // Background subagent emits multiple lifecycle and step updates mid-stream.
    chat.upsertSubagentRun({
      runId: "run_5f770274701d",
      sessionId: "web_sub_run_5f770274701d",
      agentId: "target-discovery-expert",
      agentName: "靶点调研专家",
      status: "running",
    });
    for (let i = 1; i <= 4; i += 1) {
      chat.appendSubagentStep("run_5f770274701d", {
        id: `sub_step_${i}`,
        session_id: "web_sub_run_5f770274701d",
        message_type: "tool_result",
        tool_name: "web_search",
        display_content: `hit ${i}`,
      });
    }

    // Main message completes on the same canonical id -> in-place update, ZERO duplicate rows.
    chat.completeItem(
      assistant("msg_main_round1", "修正一：我的 2700-5400 倍是错的比较\n两路都在跑。", 10),
    );

    expect(chat.messages).toHaveLength(1);
    expect(chat.messages[0].id).toBe("msg_main_round1");
    expect(chat.messages[0].display_content).toContain("两路都在跑");
    expect(chat.messages.some((m) => m.display_style === "subagent")).toBe(false);
    expect(chat.subagentRuns["run_5f770274701d"]?.messages).toHaveLength(4);
    expect(chat.subagentRuns["run_5f770274701d"]?.agentName).toBe("靶点调研专家");
  });

  it("drops an unfinished streaming bubble via discardInFlightStream", () => {
    const chat = useChatStore();
    chat.setChatId("web_test");
    chat.appendMessage({
      id: "msg_user_old",
      session_id: "web_test",
      message_type: "user_input",
      display_content: "你好",
    });
    chat.applyItemDelta("msg_draft_1", "text", "你好！我是 ATLAS。", false);
    chat.endStreaming();

    expect(chat.inFlightStreamId).toBeNull();
    expect(chat.messages.some((item) => item.data?._streaming === true)).toBe(true);

    chat.discardInFlightStream();

    expect(chat.messages.map((item) => item.id)).toEqual(["msg_user_old"]);
  });

  it("dedups repeated final assistant messages by canonical id", () => {
    const chat = useChatStore();
    chat.setQuerying(true);
    chat.completeItem(assistant("msg_same123456", "Hello Atlas", 1));
    chat.completeItem(assistant("msg_same123456", "Hello Atlas", 1));

    expect(chat.messages).toHaveLength(1);
  });

  it("ignores late text deltas after an item is already completed with message_index", () => {
    const chat = useChatStore();
    chat.completeItem(assistant("msg_done_1", "Final answer", 2));
    chat.applyItemDelta("msg_done_1", "text", " stale tail", false);

    expect(chat.messages).toHaveLength(1);
    expect(chat.messages[0].display_content).toBe("Final answer");
  });

  it("strips legacy display_style=subagent rows from setMessages and prependMessages", () => {
    const chat = useChatStore();
    chat.setMessages([
      {
        id: "subhist_run_1",
        session_id: "web_test",
        message_type: "system",
        display_content: "[子代理 worker] running",
        display_style: "subagent",
        run_id: "run_1",
      },
      assistant("msg_real_row_01", "real output"),
    ]);

    expect(chat.messages.map((item) => item.id)).toEqual(["msg_real_row_01"]);

    chat.prependMessages([
      {
        id: "subhist_run_0",
        session_id: "web_test",
        message_type: "system",
        display_content: "old subagent",
        display_style: "subagent",
      },
      assistant("msg_old_01", "older"),
    ]);
    expect(chat.messages.map((item) => item.id)).toEqual(["msg_old_01", "msg_real_row_01"]);
  });

  it("preserves multiple assistant messages while query is in flight", () => {
    const chat = useChatStore();
    chat.setQuerying(true);
    chat.completeItem(assistant("msg_one123456789", "Hello Atlas", 1));
    chat.completeItem(assistant("msg_two123456789", "Hello Atlas", 2));

    expect(chat.messages).toHaveLength(2);
    expect(chat.messages[0].id).toBe("msg_one123456789");
    expect(chat.messages[1].id).toBe("msg_two123456789");
  });

  it("prepends older history without duplicating ids", () => {
    const chat = useChatStore();
    chat.setMessages([assistant("msg_new123456789", "new")]);
    chat.prependMessages([
      assistant("msg_old123456789", "old"),
      assistant("msg_new123456789", "dup"),
    ]);
    expect(chat.messages.map((item) => item.id)).toEqual([
      "msg_old123456789",
      "msg_new123456789",
    ]);
  });

  it("hydrates messages, active_runs, and streaming_items atomically via applySnapshot", () => {
    const chat = useChatStore();
    chat.setChatId("web_snap");
    chat.applySnapshot(
      {
        snapshot_seq: 42,
        messages: [
          {
            id: "msg_u1",
            session_id: "web_snap",
            message_type: "user_input",
            display_content: "go",
            message_index: 0,
          },
        ],
        has_more: true,
        oldest_index: 0,
        total: 5,
        querying: true,
        active_runs: [
          {
            run_id: "run_main",
            session_id: "web_snap",
            state: "running",
            phase: "llm",
            iteration: 2,
          },
          {
            run_id: "run_sub_1",
            session_id: "web_sub_run_sub_1",
            agent_id: "medchem-expert",
            agent_name: "药物化学专家",
            state: "running",
            progress_message: {
              id: "sub_m1",
              session_id: "web_sub_run_sub_1",
              message_type: "tool_call",
              tool_name: "web_search",
              display_content: "TIMP1",
            },
          },
        ],
        streaming_items: [
          {
            item_id: "msg_live_1",
            message_type: "assistant_response",
            text: "partial answer",
            reasoning: "thinking step",
            reasoning_done: true,
          },
        ],
        pending_permissions: [],
      },
      "web_snap",
    );

    expect(chat.historySynced).toBe(true);
    expect(chat.historyHasMore).toBe(true);
    expect(chat.querying).toBe(true);
    expect(chat.queryStatus).toEqual({ phase: "llm", iteration: 2, toolName: "" });
    expect(chat.inFlightStreamId).toBe("msg_live_1");
    expect(chat.streamingReasoning).toBe("thinking step");
    expect(chat.streamingReasoningItemId).toBe("msg_live_1");
    expect(chat.messages.map((m) => m.id)).toEqual(["msg_u1", "msg_live_1"]);
    expect(chat.subagentRuns["run_sub_1"]?.agentName).toBe("药物化学专家");
    expect(chat.subagentRuns["run_sub_1"]?.messages).toHaveLength(1);
  });
});

describe("useChatStore reasoning stream", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("accumulates thinking tokens on canonical item_id and marks complete", () => {
    const chat = useChatStore();
    chat.applyItemDelta("msg_r1", "reasoning", "step 1", false);
    chat.applyItemDelta("msg_r1", "reasoning", " step 2", true);
    expect(chat.streamingReasoning).toBe("step 1 step 2");
    expect(chat.streamingReasoningDone).toBe(true);
    expect(chat.streamingReasoningItemId).toBe("msg_r1");
    chat.resetStreamingReasoning();
    expect(chat.streamingReasoning).toBe("");
    expect(chat.streamingReasoningDone).toBe(false);
    expect(chat.streamingReasoningItemId).toBeNull();
  });

  it("marks thinking done when assistant text starts", () => {
    const chat = useChatStore();
    chat.applyItemDelta("msg_r2", "reasoning", "plan", false);
    chat.applyItemDelta("msg_r2", "text", "Hello", false);
    expect(chat.streamingReasoning).toBe("plan");
    expect(chat.streamingReasoningDone).toBe(true);
  });

  it("starts a new thinking segment for a new item_id after the previous one completed", () => {
    const chat = useChatStore();
    chat.applyItemDelta("msg_rA", "reasoning", "plan A", false);
    chat.finishStreamingReasoning();
    chat.applyItemDelta("msg_rB", "reasoning", "plan B", false);
    expect(chat.streamingReasoning).toBe("plan B");
    expect(chat.streamingReasoningDone).toBe(false);
    expect(chat.streamingReasoningItemId).toBe("msg_rB");
  });

  it("clears leftover thinking when the query ends", () => {
    const chat = useChatStore();
    chat.setQuerying(true);
    chat.applyItemDelta("msg_r3", "reasoning", "plan", true);
    chat.setQuerying(false);
    expect(chat.streamingReasoning).toBe("");
    expect(chat.streamingReasoningDone).toBe(false);
    expect(chat.streamingReasoningItemId).toBeNull();
  });
});

describe("useChatStore mounted MCP", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("replaces the mounted list wholesale and resets on history sync", () => {
    const chat = useChatStore();
    chat.setMountedMcp([{ slug: "docs", name: "Docs MCP", tool_count: 3 }]);
    chat.setMountedMcp([{ slug: "docs", name: "Docs MCP", tool_count: 3, error: "stale" }]);
    expect(chat.mountedMcp).toHaveLength(1);
    expect(chat.mountedMcp[0].error).toBe("stale");
    chat.setMessages([assistant("a1", "hi")]);
    expect(chat.mountedMcp).toEqual([]);
    chat.setMountedMcp([{ slug: "docs", name: "Docs MCP", tool_count: 3 }]);
    chat.prependMessages([assistant("a0", "older")]);
    expect(chat.mountedMcp).toHaveLength(1);
  });
});

describe("useChatStore replace turn", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("only ticks failure while a replace is in flight", () => {
    const chat = useChatStore();
    chat.failReplaceTurn();
    expect(chat.replacePending).toBe(false);
    expect(chat.replaceFailTick).toBe(0);

    chat.beginReplaceTurn();
    expect(chat.replacePending).toBe(true);
    chat.failReplaceTurn();
    expect(chat.replacePending).toBe(false);
    expect(chat.replaceFailTick).toBe(1);

    chat.beginReplaceTurn();
    chat.completeReplaceTurn();
    chat.failReplaceTurn();
    expect(chat.replaceFailTick).toBe(1);
  });

  it("prunes ephemeral tool_call, streaming, and error rows from the replaced turn", () => {
    const chat = useChatStore();
    chat.setMessages([
      {
        id: "u1",
        session_id: "web_t",
        message_type: "user_input",
        display_content: "first",
      },
      assistant("a1", "first reply"),
      {
        id: "u2",
        session_id: "web_t",
        message_type: "user_input",
        display_content: "run sleep",
      },
      assistant("a2", ""),
      {
        id: "ephem_tc",
        session_id: "web_t",
        message_type: "tool_call",
        display_style: "tool_call",
        tool_name: "bash",
        tool_call_id: "call_1",
        display_content: "sleep 60",
        message_index: -1,
      },
      {
        id: "tr2",
        session_id: "web_t",
        message_type: "tool_result",
        display_style: "tool_result",
        tool_name: "bash",
        tool_call_id: "call_1",
        display_content: "Tool cancelled",
        is_error: true,
      },
      {
        id: "err_local",
        session_id: "web_t",
        message_type: "system",
        display_content: "session busy",
        is_error: true,
      },
    ]);

    chat.pruneReplacedTurn("u2", ["u2", "a2", "tr2"]);
    expect(chat.messages.map((item) => item.id)).toEqual(["u1", "a1"]);
  });

  it("keeps earlier turns intact when replaces_message_id is absent on another device", () => {
    const chat = useChatStore();
    chat.setMessages([
      {
        id: "u1",
        session_id: "web_t",
        message_type: "user_input",
        display_content: "first",
      },
      assistant("a1", "first reply"),
    ]);

    chat.pruneReplacedTurn("u2_unseen", ["u2_unseen"]);
    expect(chat.messages.map((item) => item.id)).toEqual(["u1", "a1"]);
  });

  it("preserves toolName only for tools phase and honors text_done in stream.snapshot", () => {
    const chat = useChatStore();
    chat.setQueryStatus("tools", 1, "file_write");
    chat.setQueryStatus("tools", 1);
    expect(chat.queryStatus).toEqual({ phase: "tools", iteration: 1, toolName: "file_write" });
    chat.setQueryStatus("running", 1);
    expect(chat.queryStatus).toEqual({ phase: "running", iteration: 1, toolName: "" });

    chat.applySnapshot(
      {
        snapshot_seq: 9,
        messages: [],
        active_runs: [{ run_id: "r1", session_id: "web_t", state: "running", phase: "tools", iteration: 0, tool_name: "file_write" }],
        streaming_items: [
          {
            item_id: "msg_pre",
            message_type: "assistant_response",
            text: "Writing file...",
            text_done: true,
          },
        ],
        pending_permissions: [],
        querying: true,
      },
      "web_t",
    );
    expect(chat.inFlightStreamId).toBeNull();
    expect(chat.messages).toHaveLength(1);
    expect(chat.messages[0]?.display_content).toBe("Writing file...");
    expect(chat.messages[0]?.data?._streaming).toBe(false);
  });

  it("clears stale toolName on tool_result completion and preserves failed subagent progress", () => {
    const chat = useChatStore();
    chat.setQueryStatus("tools", 0, "file_write");
    chat.startItem(
      {
        item_id: "tc_1",
        message_type: "tool_call",
        display_style: "tool_call",
        tool_name: "file_write",
        tool_call_id: "call_fw_1",
        display_content: "/workspace/a.md",
      },
      "web_t",
    );
    chat.startItem(
      {
        item_id: "tc_2",
        message_type: "tool_call",
        display_style: "tool_call",
        tool_name: "file_write",
        tool_call_id: "call_fw_2",
        display_content: "/workspace/b.md",
      },
      "web_t",
    );
    // First tool_result finishes while a sibling file_write is still unresolved -> keep tools phase.
    chat.completeItem({
      id: "tr_1",
      session_id: "web_t",
      message_type: "tool_result",
      tool_name: "file_write",
      tool_call_id: "call_fw_1",
      display_content: "ok",
    });
    expect(chat.queryStatus).toEqual({ phase: "tools", iteration: 0, toolName: "file_write" });

    // Last file_write resolves -> transition to llm so loading cue shows「正在思考」instead of re-flashing「写入文件」.
    chat.completeItem({
      id: "tr_2",
      session_id: "web_t",
      message_type: "tool_result",
      tool_name: "file_write",
      tool_call_id: "call_fw_2",
      display_content: "ok",
    });
    expect(chat.queryStatus).toEqual({ phase: "llm", iteration: 0, toolName: "" });

    // Failed subagent preserves last step/error progress; succeeded clears it.
    chat.upsertSubagentRun({
      runId: "run_fail_1",
      agentId: "genomics-expert",
      status: "running",
      progress: "web_search: TP53",
    });
    chat.upsertSubagentRun({
      runId: "run_fail_1",
      status: "failed",
    });
    expect(chat.subagentRuns["run_fail_1"]?.progress).toBe("web_search: TP53");

    chat.upsertSubagentRun({
      runId: "run_ok_1",
      agentId: "genomics-expert",
      status: "running",
      progress: "web_search: TP53",
    });
    chat.upsertSubagentRun({
      runId: "run_ok_1",
      status: "succeeded",
    });
    expect(chat.subagentRuns["run_ok_1"]?.progress).toBe("");
  });
});
