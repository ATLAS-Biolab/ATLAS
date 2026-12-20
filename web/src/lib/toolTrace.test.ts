import { describe, expect, it } from "vitest";
import type { DisplayMessage } from "@/types/message";
import {
  foldTraceBody,
  imageGenPixelSize,
  imageGenWorkspacePath,
  isImageGenTrace,
  isPendingToolCall,
  isStreamingAssistant,
  isToolCallWrapper,
  isTraceStepRunning,
  isUnresolvedToolCall,
  liveHasInProgressTool,
  resolvedToolCallIds,
} from "./toolTrace";

function msg(
  partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">,
): DisplayMessage {
  return {
    session_id: "s",
    display_content: "",
    ...partial,
  };
}

describe("tool_call loading pairing", () => {
  it("treats generic wrappers without tool_name as skip, not loading", () => {
    const wrapper = msg({
      id: "w1",
      message_type: "tool_call",
      display_style: "tool_call",
      display_content: "I'll search that",
    });
    expect(isPendingToolCall(wrapper)).toBe(true);
    expect(isToolCallWrapper(wrapper)).toBe(true);
    expect(isUnresolvedToolCall(wrapper, new Set())).toBe(false);
  });

  it("keeps a named tool_call unresolved until the matching tool_result lands", () => {
    const pending = msg({
      id: "c1",
      message_type: "tool_call",
      display_style: "tool_call",
      tool_name: "bash",
      tool_call_id: "call_1",
      display_content: "echo hi",
    });
    const result = msg({
      id: "r1",
      message_type: "tool_result",
      display_style: "tool_result",
      tool_name: "bash",
      tool_call_id: "call_1",
      display_content: "bash exit 0",
    });
    expect(isUnresolvedToolCall(pending, new Set())).toBe(true);
    expect(isUnresolvedToolCall(pending, resolvedToolCallIds([pending, result]))).toBe(false);
    expect(liveHasInProgressTool([pending])).toBe(true);
    expect(liveHasInProgressTool([pending, result])).toBe(false);
  });

  it("hides thinking while a background job is still running", () => {
    const job = msg({
      id: "j1",
      message_type: "tool_result",
      tool_name: "bash",
      tool_call_id: "call_job",
      data: { job: { state: "running" } },
    });
    expect(liveHasInProgressTool([job])).toBe(true);
    expect(
      liveHasInProgressTool([
        { ...job, data: { job: { state: "completed" } } },
      ]),
    ).toBe(false);
  });

  it("folds a finished tool even when it is still the last persisted message", () => {
    const search = msg({
      id: "r_search",
      message_type: "tool_result",
      display_style: "tool_result",
      tool_name: "web_search",
      tool_call_id: "call_search",
      display_content: "## Search Results",
    });
    const bash = msg({
      id: "r_bash",
      message_type: "tool_result",
      display_style: "tool_result",
      tool_name: "bash",
      tool_call_id: "call_bash",
      display_content: "ok",
    });
    const live = { querying: true, lastMessageId: search.id, resolvedCallIds: new Set(["call_search"]) };
    expect(isTraceStepRunning(search, live)).toBe(false);
    expect(isTraceStepRunning(bash, { ...live, lastMessageId: bash.id })).toBe(false);
    expect(
      isTraceStepRunning(
        msg({
          id: "c_pending",
          message_type: "tool_call",
          display_style: "tool_call",
          tool_name: "web_search",
          tool_call_id: "call_new",
        }),
        { querying: true, lastMessageId: "c_pending", resolvedCallIds: new Set() },
      ),
    ).toBe(true);
    expect(
      isTraceStepRunning(
        msg({
          id: "stream-think",
          message_type: "assistant_response",
          display_style: "thinking",
          display_content: "planning",
          data: { live: true },
        }),
        { querying: true, lastMessageId: search.id, resolvedCallIds: new Set(["call_search"]) },
      ),
    ).toBe(true);
  });

  it("does not treat finalized assistant text as a streaming hide", () => {
    expect(
      isStreamingAssistant(
        msg({ id: "msg_1", message_type: "assistant_response", display_content: "done" }),
      ),
    ).toBe(false);
    expect(
      isStreamingAssistant(
        msg({ id: "stream_1", message_type: "assistant_response", display_content: "hello" }),
      ),
    ).toBe(true);
  });
});

describe("generate_image fold body", () => {
  const prompt = "一只卡通风格的奶牛，侧身站在草地上，干净白底";

  it("keeps the drawing prompt out of the fold", () => {
    const pending = msg({
      id: "g1",
      message_type: "tool_call",
      tool_name: "generate_image",
      display_content: "生成牛的卡通图",
      data: {
        summary: "生成牛的卡通图",
        prompt,
        tool_params: { prompt },
      },
    });
    expect(isImageGenTrace(pending)).toBe(true);
    expect(foldTraceBody(pending, "生成牛的卡通图")).toBe("");
    expect(foldTraceBody(pending, "生成牛的卡通图")).not.toContain(prompt);
  });

  it("reads the workspace path and pixel size without using the prompt", () => {
    const done = msg({
      id: "g2",
      message_type: "tool_result",
      tool_name: "generate_image",
      display_content: "生成牛的卡通图",
      data: {
        summary: "生成牛的卡通图",
        prompt,
        path: "/workspace/generated/cow.png",
        details: "Generated /workspace/generated/cow.png with Seedream (1024x768)",
      },
    });
    expect(imageGenWorkspacePath(done)).toBe("/workspace/generated/cow.png");
    expect(imageGenPixelSize(done)).toEqual({ width: 1024, height: 768 });
    expect(foldTraceBody(done, "生成牛的卡通图")).toBe("");
  });

  it("does not unfold a successful preview open", () => {
    const done = msg({
      id: "p1",
      message_type: "tool_result",
      tool_name: "emit_artifact",
      display_content: "/workspace/images/covalent_inhibitor.png",
      data: {
        summary: "/workspace/images/covalent_inhibitor.png",
        details: "Opened in preview: covalent_inhibitor.png → /workspace/images/covalent_inhibitor.png",
      },
    });
    expect(foldTraceBody(done, "/workspace/images/covalent_inhibitor.png")).toBe("");
  });

  it("keeps the reason when a preview open fails", () => {
    const failed = msg({
      id: "p2",
      message_type: "tool_result",
      tool_name: "emit_artifact",
      is_error: true,
      data: {
        summary: "preview rejected",
        details: "File not found: /workspace/missing.png",
      },
    });
    expect(foldTraceBody(failed, "preview rejected")).toBe("File not found: /workspace/missing.png");
  });
});

describe("foldTraceBody", () => {
  it("does not repeat the in-flight remark as the expanded body", () => {
    const pending = msg({
      id: "c1",
      message_type: "tool_call",
      display_style: "tool_call",
      tool_name: "python",
      display_content: "检索 ChEMBL 靶点与 R",
      data: { summary: "检索 ChEMBL 靶点与 R" },
    });
    expect(foldTraceBody(pending, "检索 ChEMBL 靶点与 R")).toBe("");
  });

  it("shows the command when it differs from the remark", () => {
    const pending = msg({
      id: "c2",
      message_type: "tool_call",
      display_style: "tool_call",
      tool_name: "bash",
      display_content: "检索 ChEMBL 靶点与 R",
      data: {
        summary: "检索 ChEMBL 靶点与 R",
        tool_params: { command: "curl https://www.ebi.ac.uk/chembl" },
      },
    });
    expect(foldTraceBody(pending, "检索 ChEMBL 靶点与 R")).toBe(
      "curl https://www.ebi.ac.uk/chembl",
    );
  });

  it("keeps tool stdout when details are present", () => {
    const done = msg({
      id: "r1",
      message_type: "tool_result",
      display_style: "tool_result",
      tool_name: "bash",
      display_content: "检索 ChEMBL 靶点与 R",
      data: { summary: "检索 ChEMBL 靶点与 R", details: "CHEMBL25\nOK" },
    });
    expect(foldTraceBody(done, "检索 ChEMBL 靶点与 R")).toBe("CHEMBL25\nOK");
  });
});
