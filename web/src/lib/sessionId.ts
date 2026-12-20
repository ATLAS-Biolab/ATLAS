/** Primary UI chat: `web_` + 12 hex (matches core.session.ids / shortId). */
const USER_FACING_CHAT_ID = /^web_[0-9a-f]{12}$/i;

/** Research-review companion: `web_review_` + 12 hex. */
const REVIEW_CHAT_ID = /^web_review_[0-9a-f]{12}$/i;

/** False for sub-agent (`web_sub_*`) / review / team internal transcripts. */
export function isUserFacingChatSessionId(id: string): boolean {
  return USER_FACING_CHAT_ID.test(id);
}

export function isReviewSessionId(id: string): boolean {
  return REVIEW_CHAT_ID.test(id);
}

/**
 * Hidden transcript for a delegated run (`web_sub_{run_id}`).
 * Synthetic fallbacks like `msg_xxx:agent-id` are not persisted sessions.
 */
export function subagentTranscriptSessionId(runId: string): string {
  const id = runId.trim();
  if (!id || id.includes(":")) return "";
  return id.startsWith("web_sub_") ? id : `web_sub_${id}`;
}
