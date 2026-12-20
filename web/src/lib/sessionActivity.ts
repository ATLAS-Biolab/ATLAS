/**
 * One status under the last reply of the open session.
 * Yellow waits, red endings, blue done. Running stays the gray spinner.
 * Opening the session does not clear it.
 */

export type SessionActivity =
  | "idle"
  | "running"
  | "needs_answer"
  | "needs_auth"
  | "done"
  | "failed"
  | "cancelled"
  | "interrupted";

export type OutcomeTone = "wait" | "bad" | "done" | "run";

export type OutcomeKey =
  | "needsAuth"
  | "needsConfirmation"
  | "needsAnswer"
  | "failed"
  | "interrupted"
  | "cancelled"
  | "done"
  | "running";

export interface TurnOutcome {
  tone: OutcomeTone;
  key: OutcomeKey;
}

const ACTIVITIES = new Set<SessionActivity>([
  "idle",
  "running",
  "needs_answer",
  "needs_auth",
  "done",
  "failed",
  "cancelled",
  "interrupted",
]);

export function isSessionActivity(value: unknown): value is SessionActivity {
  return typeof value === "string" && ACTIVITIES.has(value as SessionActivity);
}

export function presentTurnOutcome(input: {
  querying: boolean;
  pendingPermission: boolean;
  pendingUiKind: string | null;
  activity: SessionActivity;
  hasTranscript: boolean;
}): TurnOutcome | null {
  if (!input.hasTranscript) return null;
  if (input.pendingPermission) return { tone: "wait", key: "needsAuth" };
  if (input.pendingUiKind) return { tone: "wait", key: "needsAnswer" };
  // Thinking and Stop are the running signal. A leftover "running" row after
  // Stop is the turn winding down, not a status to print under the reply.
  if (input.querying || input.activity === "running") return null;
  if (input.activity === "needs_auth") return { tone: "wait", key: "needsAuth" };
  if (input.activity === "needs_answer") return { tone: "wait", key: "needsAnswer" };
  if (input.activity === "failed") return { tone: "bad", key: "failed" };
  if (input.activity === "interrupted") return { tone: "bad", key: "interrupted" };
  if (input.activity === "cancelled") return { tone: "bad", key: "cancelled" };
  if (input.activity === "done") return { tone: "done", key: "done" };
  return null;
}

function isWaiting(activity: string | null | undefined): boolean {
  return activity === "needs_answer" || activity === "needs_auth";
}

export function rowActivity(
  settled: string | null | undefined,
  settledRunId: string | null | undefined,
  listed: string | null | undefined,
  listedRunId: string | null | undefined,
): string | null | undefined {
  // A failed or stopped run beats a leftover card. A clean done does not:
  // ask_user ends the run as done and leaves the question open.
  if (settled === "failed" || settled === "cancelled" || settled === "interrupted") return settled;
  if (isWaiting(listed) && (!settledRunId || settledRunId === listedRunId)) return listed;
  if (settled === "done" && settledRunId && listedRunId && settledRunId !== listedRunId) return null;
  if (settled && settled !== "done" && settledRunId && settledRunId !== listedRunId) return settled;
  if (isWaiting(listed)) return listed;
  return settled || listed;
}

/** Terminal list dot is hidden once this run was opened. Waiting cards stay. */
export function endingIsSeen(input: {
  current?: boolean;
  /** The user marked this row unread. Show the dot even while the session is open. */
  pinnedUnread?: boolean;
  runId?: string | null;
  listedRunId?: string | null;
  listedUnseen?: boolean;
  rememberedRunId?: string | null;
}): boolean {
  if (input.pinnedUnread) return false;
  if (input.current) return true;
  const runId = input.runId || "";
  if (!runId) return false;
  if (input.rememberedRunId && input.rememberedRunId === runId) return true;
  return runId === (input.listedRunId || "") && input.listedUnseen === false;
}

/** List dot. A seen ending stays hidden; a waiting card stays until it is answered. */
export function listOutcome(
  activity: string | null | undefined,
  options?: { seen?: boolean; pinnedUnread?: boolean },
): { tone: OutcomeTone; key: OutcomeKey } | null {
  if (activity === "needs_auth") return { tone: "wait", key: "needsAuth" };
  if (activity === "needs_answer") return { tone: "wait", key: "needsAnswer" };
  if (options?.seen) return null;
  if (activity === "failed") return { tone: "bad", key: "failed" };
  if (activity === "interrupted") return { tone: "bad", key: "interrupted" };
  if (activity === "cancelled") return { tone: "bad", key: "cancelled" };
  if (activity === "done") return { tone: "done", key: "done" };
  if (options?.pinnedUnread) return { tone: "done", key: "done" };
  return null;
}
