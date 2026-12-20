import { ref } from "vue";
import { apiFetch } from "@/api/client";

/** session id -> run id the server has marked opened. Memory only; the database is the source. */
const seenRuns = ref<Record<string, string>>({});
/** Sessions the user just marked unread. Cleared when that session is opened again. */
const pinnedUnread = ref<Record<string, true>>({});
const tails = new Map<string, Promise<void>>();

export function useSeenRuns() {
  return seenRuns;
}

export function usePinnedUnread() {
  return pinnedUnread;
}

export function rememberSessionRunSeen(sessionId: string, runId: string) {
  if (!sessionId || !runId || seenRuns.value[sessionId] === runId) return;
  seenRuns.value = { ...seenRuns.value, [sessionId]: runId };
}

export function forgetSessionRunSeen(sessionId: string) {
  if (!sessionId || !(sessionId in seenRuns.value)) return;
  const next = { ...seenRuns.value };
  delete next[sessionId];
  seenRuns.value = next;
}

export function pinSessionUnread(sessionId: string) {
  if (!sessionId || pinnedUnread.value[sessionId]) return;
  pinnedUnread.value = { ...pinnedUnread.value, [sessionId]: true };
}

export function unpinSessionUnread(sessionId: string) {
  if (!sessionId || !pinnedUnread.value[sessionId]) return;
  const next = { ...pinnedUnread.value };
  delete next[sessionId];
  pinnedUnread.value = next;
}

async function postSeen(sessionId: string): Promise<string | null> {
  const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/seen`, {
    method: "POST",
    body: "{}",
  });
  if (!res.ok) return null;
  const data = (await res.json()) as { seen_run_id?: unknown };
  const runId = typeof data.seen_run_id === "string" ? data.seen_run_id : "";
  if (!runId) return null;
  rememberSessionRunSeen(sessionId, runId);
  unpinSessionUnread(sessionId);
  return runId;
}

/** Ask the server to mark the latest finished run. A run still going is left unread. */
export function acknowledgeSessionSeen(sessionId: string): Promise<string | null> {
  if (!sessionId) return Promise.resolve(null);
  const prev = tails.get(sessionId) ?? Promise.resolve();
  let result: string | null = null;
  const next = prev.catch(() => undefined).then(async () => {
    try {
      result = await postSeen(sessionId);
    } catch {
      result = null;
    }
    unpinSessionUnread(sessionId);
  });
  tails.set(sessionId, next);
  return next.then(() => result);
}

/** Clear the opened run after any in-flight "seen" for this session. */
export function requestSessionUnseen(sessionId: string): Promise<boolean> {
  if (!sessionId) return Promise.resolve(false);
  const prev = tails.get(sessionId) ?? Promise.resolve();
  let ok = false;
  const next = prev.catch(() => undefined).then(async () => {
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/unseen`, {
        method: "POST",
        body: "{}",
      });
      ok = res.ok;
      if (ok) {
        forgetSessionRunSeen(sessionId);
        pinSessionUnread(sessionId);
      }
    } catch {
      ok = false;
    }
  });
  tails.set(sessionId, next);
  return next.then(() => ok);
}
