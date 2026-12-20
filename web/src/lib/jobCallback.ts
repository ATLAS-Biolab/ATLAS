import type { DisplayMessage } from "@/types/message";

/** Completion notice injected by the sandbox/HPC job callback — model-only. */
export function isJobCallbackNotice(msg: DisplayMessage | null | undefined): boolean {
  if (!msg) return false;
  return String(msg.data?.source || "") === "job_callback";
}

export type ChatCycleRole = "user" | "agent";

/**
 * A job wake already opened the next agent cycle while this form was still
 * blank. Treat it as not filled: drop the card. Do not invent a skipped
 * submission — the completion notice is what continued the task.
 * A user row before any later agent cycle is a real reply, not this case.
 */
export function formLeftBlankByLaterCycle(rolesAfter: readonly ChatCycleRole[]): boolean {
  for (const role of rolesAfter) {
    if (role === "user") return false;
    if (role === "agent") return true;
  }
  return false;
}
