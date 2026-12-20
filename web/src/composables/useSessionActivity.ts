import { ref, watch, type Ref } from "vue";
import { apiFetch } from "@/api/client";
import { isSessionActivity, type SessionActivity } from "@/lib/sessionActivity";
import { useRuntimeStore } from "@/stores/runtime";

/** Latest settled activity for the open session. Terminal states live on the server. */
export function useSessionActivity(
  sessionId: Ref<string | null | undefined>,
  querying: Ref<boolean>,
) {
  const runtime = useRuntimeStore();
  const activity = ref<SessionActivity>("idle");
  let token = 0;

  function rememberSettled(id: string | null | undefined) {
    if (!id) return;
    const known = runtime.settled[id];
    if (known) activity.value = known;
  }

  async function refresh() {
    const id = sessionId.value;
    const mine = ++token;
    if (!id) {
      activity.value = "idle";
      return;
    }
    const next = await fetchSessionActivity(id);
    if (mine !== token) return;
    // Stop unlocks the composer before the run row is finished. A "running"
    // read from that window is the turn winding down, not a live task.
    if (next === "running" && !querying.value) {
      activity.value = runtime.settled[id] ?? "idle";
      return;
    }
    activity.value = next;
  }

  watch(
    sessionId,
    () => {
      activity.value = "idle";
      rememberSettled(sessionId.value);
      void refresh();
    },
    { immediate: true },
  );

  watch(
    () => {
      const id = sessionId.value;
      return id ? (runtime.settled[id] ?? null) : null;
    },
    (state) => {
      if (state) activity.value = state;
    },
  );

  watch(querying, (now, was) => {
    if (was && !now) void refresh();
  });

  return { activity, refresh };
}

async function fetchSessionActivity(sessionId: string): Promise<SessionActivity> {
  try {
    const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/runtime`);
    if (!res.ok) return "idle";
    const data = (await res.json()) as { activity?: unknown };
    return isSessionActivity(data.activity) ? data.activity : "idle";
  } catch {
    return "idle";
  }
}
