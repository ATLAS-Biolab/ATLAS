/** chat_ui kind helpers — interactive vs display, human-facing labels. */

import enUS from "@/locales/en-US.json";
import zhCN from "@/locales/zh-CN.json";

const INTERACTIVE_UI_KINDS = new Set([
  "feedback.quick_pick",
  "feedback.multi_select",
  "feedback.confirm",
  "feedback.text_input",
  "feedback.date_input",
  "feedback.date_range",
  "feedback.form",
  "workflow.node_editor",
]);

export function isInteractiveUiKind(kind: string): boolean {
  return INTERACTIVE_UI_KINDS.has(kind);
}

/** Hide technical kind strings (e.g. feedback.multi_select) from the UI chrome. */
export function shouldShowUiBlockTitle(block: { kind: string; title?: string }): boolean {
  if (isInteractiveUiKind(block.kind) || block.kind === "feedback.plan_confirm") return false;
  const title = block.title?.trim();
  if (!title || title === block.kind) return false;
  return true;
}

export function uiBlockDisplayTitle(block: { kind: string; title?: string }): string {
  return block.title?.trim() || block.kind;
}

export type FeedbackReplyItem = {
  /** Question / field label when present (feedback.form). */
  label?: string;
  value: string;
};

/** Parse user feedback string back into display items per kind. */
export function parseSubmittedFeedback(kind: string, value: string): string[] {
  return parseFeedbackReplyItems(kind, value).map((item) =>
    item.label ? `${item.label}: ${item.value}` : item.value,
  );
}

const FORM_WIRE_LINE = /^(.+?)[:：]\s*(.*)$/;

/** Fixed form Cancel sends `common.cancel` in whichever locale the user had. */
const FORM_CANCEL_REPLIES = new Set([zhCN.common.cancel, enUS.common.cancel]);

/** Whole-form decline, not a field answer. */
export function isFormCancelReply(value: string): boolean {
  return FORM_CANCEL_REPLIES.has(value.trim());
}

/**
 * Plan decisions and form Cancel are ordinary user replies.
 * Returns the bubble text, or null when the reply stays a pick card.
 */
export function feedbackReplyAsUserText(
  reply: { kind: string; items: FeedbackReplyItem[] } | null | undefined,
): string | null {
  if (!reply?.items.length) return null;
  if (reply.kind === "feedback.plan_confirm") {
    return reply.items.map((item) => item.value).join("\n");
  }
  if (
    reply.kind === "feedback.form" &&
    reply.items.length === 1 &&
    !reply.items[0]?.label &&
    isFormCancelReply(reply.items[0].value)
  ) {
    return reply.items[0].value;
  }
  return null;
}

/** Typed in the composer, not submitted from an ask_user / feedback card. */
export function isComposerInput(data: Record<string, unknown> | null | undefined): boolean {
  return data?.input_origin === "composer";
}

/** Submitted from an ask_user / feedback card. */
export function isUiInput(data: Record<string, unknown> | null | undefined): boolean {
  return data?.input_origin === "ui";
}

/**
 * ask_user submits one `label: answer` line per question.
 * A free-typed composer message is not that wire format.
 */
export function looksLikeSubmittedForm(value: string): boolean {
  const lines = value
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  return lines.length > 0 && lines.every((line) => FORM_WIRE_LINE.test(line));
}

/**
 * Structured parse for chat UI — keeps wire format as plain text for the model,
 * but lets the frontend render Q/A cards.
 */
export function parseFeedbackReplyItems(kind: string, value: string): FeedbackReplyItem[] {
  const trimmed = value.trim();
  if (!trimmed) return [];
  if (kind === "feedback.form") {
    return trimmed
      .split("\n")
      .map((part) => part.trim())
      .filter(Boolean)
      .map((line) => {
        // ask_user submits `label: answer` (ASCII colon); tolerate fullwidth `：`.
        const match = line.match(FORM_WIRE_LINE);
        if (!match) return { value: line };
        return { label: match[1].trim(), value: match[2].trim() };
      });
  }
  if (
    kind === "feedback.multi_select" ||
    kind === "workflow.node_editor" ||
    kind === "feedback.date_range"
  ) {
    return trimmed
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean)
      .map((item) => ({ value: item }));
  }
  return [{ value: trimmed }];
}
