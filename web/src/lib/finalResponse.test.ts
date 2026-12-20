import { describe, expect, it } from "vitest";
import type { DisplayMessage } from "@/types/message";
import {
  findFinalResponse,
  findFinalResponses,
  isSubstantialAssistantText,
  joinFinalResponseText,
  lastRealToolAssistantIndex,
  shouldOmitFromProcessFold,
  toolsFollowingAssistant,
} from "./finalResponse";

function msg(
  partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">,
): DisplayMessage {
  return {
    session_id: "s",
    display_content: "",
    ...partial,
  };
}

describe("isSubstantialAssistantText", () => {
  it("treats mermaid/headings and long bodies as published content", () => {
    expect(isSubstantialAssistantText("先记个 todo")).toBe(false);
    expect(isSubstantialAssistantText("```mermaid\ngraph LR\nA-->B\n```")).toBe(true);
    expect(isSubstantialAssistantText("## 标题\n短")).toBe(true);
    expect(isSubstantialAssistantText("x".repeat(160))).toBe(true);
    expect(
      isSubstantialAssistantText("短结论。\n\n--- CONTINUE ---\n1. 下一问\n--- END ---"),
    ).toBe(false);
  });
});

describe("toolsFollowingAssistant", () => {
  it("collects tool_result names until the next assistant/user row", () => {
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "hi" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "web_search" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: "done" }),
    ];
    expect(toolsFollowingAssistant(msgs, 0)).toEqual(["todo_write", "web_search"]);
    expect(toolsFollowingAssistant(msgs, 3)).toEqual([]);
  });
});

describe("findFinalResponses", () => {
  it("keeps long body and short trailing coda after todo_write-only rounds", () => {
    const body = "## 肝纤维化\n\n".padEnd(200, "x");
    const coda = "如果你想进一步了解，随时告诉我。";
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "好的，我先介绍。" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: body }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a3", message_type: "assistant_response", display_content: coda }),
    ];
    const finals = findFinalResponses(msgs);
    expect(finals.map((m) => m.id)).toEqual(["a1", "a2", "a3"]);
    expect(joinFinalResponseText(finals)).toContain(body.trim());
    expect(joinFinalResponseText(finals)).toContain(coda);
    expect(findFinalResponse(msgs)?.id).toBe("a3");
  });

  it("does not let a mid-turn todo_write-only step enter the final tail", () => {
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "先记个 todo" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: "去搜索" }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "web_search" }),
      msg({ id: "a3", message_type: "assistant_response", display_content: "这是最终结论。" }),
    ];
    expect(lastRealToolAssistantIndex(msgs)).toBe(2);
    expect(findFinalResponses(msgs).map((m) => m.id)).toEqual(["a3"]);
  });

  it("treats todo_write + real tool in the same round as having real tools", () => {
    const long = "x".repeat(300);
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: long }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "bash" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: "短结论" }),
    ];
    expect(findFinalResponses(msgs).map((m) => m.id)).toEqual(["a2"]);
  });

  it("uses the sole no-tool answer when there is no side-channel noise", () => {
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "直接回答" }),
    ];
    expect(findFinalResponses(msgs).map((m) => m.id)).toEqual(["a1"]);
  });

  it("keeps substantial todo-only figures when a later real tool draws the last chart", () => {
    const fig1 = "**图 1**\n\n```mermaid\ngraph LR\nA-->B\n```\n".padEnd(200, ".");
    const fig2 = "**图 2**\n\n```mermaid\ngraph TD\nC-->D\n```\n".padEnd(200, ".");
    const fig4 = "**图 4 · 数据图表**\n\n示意性数据，对应前三张流程图。";
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: fig1 }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: fig2 }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a3", message_type: "assistant_response", display_content: "开始画数据图" }),
      msg({ id: "t3", message_type: "tool_result", tool_name: "python" }),
      msg({ id: "t4", message_type: "tool_result", tool_name: "emit_artifact" }),
      msg({ id: "a4", message_type: "assistant_response", display_content: fig4 }),
    ];
    expect(lastRealToolAssistantIndex(msgs)).toBe(4);
    expect(findFinalResponses(msgs).map((m) => m.id)).toEqual(["a1", "a2", "a4"]);
  });
});

describe("shouldOmitFromProcessFold", () => {
  it("hides todo results and final-tail assistants from the fold", () => {
    const body = "x".repeat(200);
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "开场" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: body }),
      msg({ id: "t2", message_type: "tool_result", tool_name: "todo_write" }),
      msg({ id: "a3", message_type: "assistant_response", display_content: "客套收尾" }),
    ];
    const finalIds = new Set(findFinalResponses(msgs).map((m) => m.id));
    expect([...finalIds]).toEqual(["a1", "a2", "a3"]);
    expect(shouldOmitFromProcessFold(msgs, 0, finalIds)).toBe(true);
    expect(shouldOmitFromProcessFold(msgs, 1, finalIds)).toBe(true);
    expect(shouldOmitFromProcessFold(msgs, 2, finalIds)).toBe(true);
    expect(shouldOmitFromProcessFold(msgs, 4, finalIds)).toBe(true);
  });

  it("strips the continue-rail block from copy text", () => {
    const msgs = [
      msg({
        id: "a1",
        message_type: "assistant_response",
        display_content: "结论。\n\n--- CONTINUE ---\n1. 下一问\n--- END ---",
      }),
    ];
    expect(joinFinalResponseText(msgs)).toBe("结论。");
  });

  it("keeps real-tool intermediate assistant text foldable", () => {
    const msgs = [
      msg({ id: "a1", message_type: "assistant_response", display_content: "搜索中" }),
      msg({ id: "t1", message_type: "tool_result", tool_name: "web_search" }),
      msg({ id: "a2", message_type: "assistant_response", display_content: "结论" }),
    ];
    const finalIds = new Set(findFinalResponses(msgs).map((m) => m.id));
    expect(shouldOmitFromProcessFold(msgs, 0, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 1, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 2, finalIds)).toBe(true);
  });

  it("folds intermediate subagent_wait narration into process trace once final synthesis lands", () => {
    const msgs = [
      msg({ id: "t1", message_type: "tool_result", tool_name: "delegate" }),
      msg({
        id: "w1",
        message_type: "assistant_response",
        display_content: "两位专家已并行启动，正在等待返回结果。",
        data: { subagent_wait: true },
      }),
      msg({
        id: "w2",
        message_type: "assistant_response",
        display_content: "药物化学结果已返回，等待药理与安全专家完成。",
        data: { subagent_wait: true },
      }),
      msg({
        id: "final",
        message_type: "assistant_response",
        display_content: "## 阿司匹林 vs 布洛芬：一张对比表",
      }),
    ];
    const finalIds = new Set(findFinalResponses(msgs).map((m) => m.id));
    expect([...finalIds]).toEqual(["final"]);
    expect(shouldOmitFromProcessFold(msgs, 1, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 2, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 3, finalIds)).toBe(true);
  });

  it("folds short waiting updates before final synthesis in async-delegate turns without subagent_wait", () => {
    const msgs = [
      msg({
        id: "d1",
        message_type: "tool_result",
        tool_name: "delegate",
        data: { status: "running", subagent_runs: [{ run_id: "run_1", status: "running" }] },
      }),
      msg({
        id: "w1",
        message_type: "assistant_response",
        display_content: "两位专家已并行启动，正在等待返回结果。",
      }),
      msg({
        id: "w2",
        message_type: "assistant_response",
        display_content: "药物化学结果已返回，等待药理与安全专家完成。",
      }),
      msg({
        id: "final",
        message_type: "assistant_response",
        display_content: "## 阿司匹林 vs 布洛芬：一张对比表\n\n| 项目 | 值 |",
      }),
    ];
    const finalIds = new Set(findFinalResponses(msgs).map((m) => m.id));
    expect([...finalIds]).toEqual(["final"]);
    expect(shouldOmitFromProcessFold(msgs, 1, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 2, finalIds)).toBe(false);
    expect(shouldOmitFromProcessFold(msgs, 3, finalIds)).toBe(true);
  });
});
