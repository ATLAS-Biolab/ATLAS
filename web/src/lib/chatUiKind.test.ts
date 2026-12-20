import { describe, expect, it } from "vitest";
import {
  feedbackReplyAsUserText,
  isComposerInput,
  isFormCancelReply,
  isInteractiveUiKind,
  isUiInput,
  looksLikeSubmittedForm,
  parseFeedbackReplyItems,
  parseSubmittedFeedback,
  shouldShowUiBlockTitle,
} from "./chatUiKind";

describe("chatUiKind", () => {
  it("marks feedback and workflow kinds as interactive", () => {
    expect(isInteractiveUiKind("feedback.multi_select")).toBe(true);
    expect(isInteractiveUiKind("workflow.node_editor")).toBe(true);
    expect(isInteractiveUiKind("feedback.plan_confirm")).toBe(false);
    expect(isInteractiveUiKind("table")).toBe(false);
    expect(isInteractiveUiKind("links")).toBe(false);
  });

  it("parses comma-separated feedback values", () => {
    expect(parseSubmittedFeedback("feedback.multi_select", "分析, 报告")).toEqual(["分析", "报告"]);
    expect(parseSubmittedFeedback("feedback.text_input", "hello")).toEqual(["hello"]);
  });

  it("parses ask_user form replies into labeled items", () => {
    const text =
      "你希望通路图的展示方式是？: A. Mermaid 代码图\n" +
      "细胞类型层面，希望重点展示哪些？: 肝星状细胞 (HSC) 激活";
    expect(parseFeedbackReplyItems("feedback.form", text)).toEqual([
      { label: "你希望通路图的展示方式是？", value: "A. Mermaid 代码图" },
      { label: "细胞类型层面，希望重点展示哪些？", value: "肝星状细胞 (HSC) 激活" },
    ]);
    expect(parseSubmittedFeedback("feedback.form", text)).toEqual([
      "你希望通路图的展示方式是？: A. Mermaid 代码图",
      "细胞类型层面，希望重点展示哪些？: 肝星状细胞 (HSC) 激活",
    ]);
  });

  it("shows form Cancel as a user reply, not a pick chip", () => {
    expect(isFormCancelReply("取消")).toBe(true);
    expect(isFormCancelReply("Cancel")).toBe(true);
    expect(isFormCancelReply("确认提交")).toBe(false);
    expect(
      feedbackReplyAsUserText({
        kind: "feedback.form",
        items: [{ value: "取消" }],
      }),
    ).toBe("取消");
    expect(
      feedbackReplyAsUserText({
        kind: "feedback.form",
        items: [{ label: "是否提交", value: "确认提交" }],
      }),
    ).toBeNull();
    expect(
      feedbackReplyAsUserText({
        kind: "feedback.plan_confirm",
        items: [{ value: "同意，按此计划执行" }],
      }),
    ).toBe("同意，按此计划执行");
  });

  it("treats composer text as a normal message, not a form submit", () => {
    expect(isComposerInput({ input_origin: "composer" })).toBe(true);
    expect(isUiInput({ input_origin: "ui" })).toBe(true);
    expect(isComposerInput(undefined)).toBe(false);
    expect(looksLikeSubmittedForm("数据放在哪: 本地\n要不要续跑: 要")).toBe(true);
    expect(looksLikeSubmittedForm("没事")).toBe(false);
    expect(
      looksLikeSubmittedForm("先交续跑（主线）\nhpc_submit app=gromacs\n不要传任何文件。"),
    ).toBe(false);
  });

  it("hides technical titles for interactive kinds", () => {
    expect(
      shouldShowUiBlockTitle({ kind: "feedback.multi_select", title: "feedback.multi_select" }),
    ).toBe(false);
    expect(
      shouldShowUiBlockTitle({ kind: "feedback.plan_confirm", title: "Historical plan" }),
    ).toBe(false);
    expect(shouldShowUiBlockTitle({ kind: "table", title: "Lipinski" })).toBe(true);
    expect(shouldShowUiBlockTitle({ kind: "table", title: "table" })).toBe(false);
  });
});
