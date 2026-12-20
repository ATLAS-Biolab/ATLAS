export interface SessionForkOrigin {
  source_session_id: string;
  source_message_id: string;
  source_message_index: number;
}

export interface SessionReviewOrigin {
  source_session_id: string;
}

export interface ChatSessionItem {
  id: string;
  user_id: string;
  /** `assistant` is the user's one permanent assistant thread. */
  kind?: "chat" | "assistant";
  project_id: string | null;
  parent_session_id?: string | null;
  title: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  /** Settled status from the session list. Absent on older payloads. */
  activity?: string;
  /** Run that produced `activity`. Opening this run clears its list dot. */
  activity_run_id?: string | null;
  /** True when `activity_run_id` is not the run the user has already opened. */
  activity_unseen?: boolean;
  seen_run_id?: string | null;
  fork_origin?: SessionForkOrigin | null;
  review_origin?: SessionReviewOrigin | null;
}

/**
 * Pre-assistant standalone daily chats (`kind='chat'` without a project) are
 * kept read-only for compatibility.
 */
export function isArchivedLegacySession(session: ChatSessionItem | null | undefined): boolean {
  return Boolean(
    session &&
      session.kind !== "assistant" &&
      !session.project_id &&
      !session.parent_session_id,
  );
}

export function sessionCanPrompt(session: ChatSessionItem | null | undefined): boolean {
  return Boolean(session) && !isArchivedLegacySession(session);
}

/**
 * Whether the chat composer should render.
 *
 * `projectWritable` is `null` only when no project is selected (assistant thread
 * or archived legacy daily chat). When a project is selected but not loaded yet,
 * pass `false` so the send box stays hidden until the project is known.
 */
export function workspaceComposerEnabled(
  session: ChatSessionItem | null | undefined,
  projectWritable: boolean | null,
): boolean {
  if (projectWritable === false) return false;
  return sessionCanPrompt(session);
}

export function sessionCanManage(session: ChatSessionItem | null | undefined): boolean {
  return Boolean(session);
}
