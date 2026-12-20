import { describe, expect, it } from "vitest";
import type { DisplayMessage } from "@/types/message";
import {
  LIVE_THINKING_ID,
  interleavePersistedThinking,
  liveThinkingHostIndex,
  liveThinkingTrace,
  persistedThinkingTraces,
  thinkingCanExpand,
  thinkingIdFor,
} from "./thinkingTrace";

function msg(
  partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">,
): DisplayMessage {
  return {
    session_id: "s",
    display_content: "",
    ...partial,
  };
}

function isToolBoundary(row: DisplayMessage): boolean {
  return row.message_type === "tool_result" || row.message_type === "tool_call";
}

describe("thinking traces", () => {
  it("projects an omitted thinking row that hydrates from the assistant id", () => {
    const messages = [
      msg({
        id: "a1",
        message_type: "assistant_response",
        display_content: "answer",
        data: { reasoning_omitted: true },
      }),
    ];
    const traces = persistedThinkingTraces(messages);
    expect(traces).toHaveLength(1);
    expect(traces[0]?.id).toBe(thinkingIdFor("a1"));
    expect(traces[0]?.display_content).toBe("");
    expect(traces[0]?.data).toMatchObject({
      reasoning_omitted: true,
      source_message_id: "a1",
    });
    expect(thinkingCanExpand(traces[0]!)).toBe(true);
  });

  it("projects one completed thinking row per assistant that stored reasoning", () => {
    const messages = [
      msg({
        id: "a1",
        message_type: "assistant_response",
        display_content: "answer 1",
        data: { reasoning_content: "  plan A  " },
      }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "bash", display_content: "ok" }),
      msg({
        id: "a2",
        message_type: "assistant_response",
        display_content: "answer 2",
        data: { reasoning_content: "plan B" },
      }),
    ];
    const traces = persistedThinkingTraces(messages);
    expect(traces.map((row) => ({ id: row.id, text: row.display_content, style: row.display_style }))).toEqual([
      { id: thinkingIdFor("a1"), text: "plan A", style: "thinking" },
      { id: thinkingIdFor("a2"), text: "plan B", style: "thinking" },
    ]);
  });

  it("keeps live thinking until the same text is persisted on an assistant", () => {
    const live = liveThinkingTrace([], "planning", false);
    expect(live?.id).toBe(LIVE_THINKING_ID);
    expect(live?.data?.live).toBe(true);

    const folded = liveThinkingTrace([], "planning", true);
    expect(folded?.data?.live).toBe(false);

    const persisted = [
      msg({
        id: "a1",
        message_type: "assistant_response",
        data: { reasoning_content: "planning" },
      }),
    ];
    expect(liveThinkingTrace(persisted, "planning", true)).toBeNull();
  });

  it("places live thinking before the assistant after the latest tool boundary", () => {
    const firstRound = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "draft" }),
    ];
    expect(liveThinkingHostIndex(firstRound, isToolBoundary)).toBe(0);

    const afterTools = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "draft" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "bash" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: "final" }),
    ];
    expect(liveThinkingHostIndex(afterTools, isToolBoundary)).toBe(2);

    const waiting = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "draft" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "bash" }),
    ];
    expect(liveThinkingHostIndex(waiting, isToolBoundary)).toBe(-1);
  });

  it("does not project worker thinking onto the parent timeline", () => {
    const messages = [
      msg({
        id: "main",
        message_type: "assistant_response",
        display_content: "delegating",
        data: { reasoning_content: "ask experts" },
      }),
      msg({
        id: "worker",
        message_type: "assistant_response",
        display_style: "subagent",
        display_content: "EGFR notes",
        data: { reasoning_content: "scan Open Targets" },
        run_id: "run_1",
        agent_id: "target-discovery-expert",
      }),
    ];
    expect(persistedThinkingTraces(messages).map((row) => row.display_content)).toEqual([
      "ask experts",
    ]);
    expect(liveThinkingHostIndex(messages, isToolBoundary)).toBe(0);
  });

  it("interleaves thinking in a worker transcript", () => {
    const rows = interleavePersistedThinking([
      msg({
        id: "a1",
        message_type: "assistant_response",
        display_content: "EGFR notes",
        data: { reasoning_content: "scan Open Targets" },
      }),
    ]);
    expect(rows.map((row) => row.display_style || "default")).toEqual(["thinking", "default"]);
    expect(rows[0]?.display_content).toBe("scan Open Targets");
  });

  it("treats subagent_wait assistant rows as boundaries so new live thinking appends after them", () => {
    const messages = [
      msg({ id: "d1", message_type: "tool_result", tool_name: "delegate" }),
      msg({
        id: "w1",
        message_type: "assistant_response",
        display_content: "两位专家已并行启动，正在等待返回结果。",
        data: { subagent_wait: true, reasoning_content: "wait 1" },
      }),
      msg({
        id: "w2",
        message_type: "assistant_response",
        display_content: "药物化学结果已返回，等待药理与安全专家完成。",
        data: { subagent_wait: true, reasoning_content: "wait 2" },
      }),
    ];
    expect(liveThinkingHostIndex(messages, isToolBoundary)).toBe(-1);

    const withStreamingFinal = [
      ...messages,
      msg({ id: "stream-final", message_type: "assistant_response", display_content: "## 对比表" }),
    ];
    expect(liveThinkingHostIndex(withStreamingFinal, isToolBoundary)).toBe(3);
  });
});
