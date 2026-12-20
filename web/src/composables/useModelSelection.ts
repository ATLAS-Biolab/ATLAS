import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { updateSessionPreferences, type SessionPreferencesInput } from "@/lib/sessionCommands";
import { useAuthStore } from "@/stores/auth";
import {
  useLlmStore,
  type LlmModelItem,
  type SessionThinkingPref,
  type ThinkingPref,
} from "@/stores/llm";
import type {
  SessionPreferencesPayload,
  SessionThinkingPayload,
  SessionUpdatedPayload,
} from "@/types/stream";

const SESSION_PREFERENCE_REASONS = new Set(["session_selection", "slash_command:/model"]);

export type LlmChoicePatch = {
  selection?: string;
  thinkingEnabled?: boolean;
  thinkingEffort?: string | null;
};

export type ApplyLlmChoiceOptions = {
  /** Update the user's Last Used selection for future new drafts (default true). */
  updateLastUsed?: boolean;
};

export type TurnSeedPreferences = {
  selection?: string;
  thinking_enabled?: boolean;
  thinking_effort?: string;
};

export type UseModelSelectionOptions = {
  onSaveError?: () => void;
  getSessionId?: () => string | null;
  getProjectId?: () => string | null;
  isSessionPersisted?: () => boolean;
};

type LlmSettingsSnapshot = {
  selection: string;
  platformDefaultSelection: string;
  pinnedModels: string[];
  thinking: Record<string, ThinkingPref>;
};

type SessionPreferenceSnapshot = {
  sessionId: string;
  selection: string | null;
  thinking: SessionThinkingPref | null;
  pinned: boolean;
};

type SaveCoordinator = {
  revision: number;
  mutationSeq: number;
  lastUsedIntentSeq: number;
  confirmed: LlmSettingsSnapshot;
  saveTail: Promise<boolean> | null;
  saveIsDraft: boolean;
  sessionMutationSeqs: Map<string, number>;
  sessionSaves: Map<string, Promise<boolean>>;
  confirmedSession: SessionPreferenceSnapshot | null;
};

const coordinators = new WeakMap<object, SaveCoordinator>();

function cloneThinking(map: Record<string, ThinkingPref>): Record<string, ThinkingPref> {
  const out: Record<string, ThinkingPref> = {};
  for (const [id, pref] of Object.entries(map)) {
    out[id] = { enabled: pref.enabled, effort: pref.effort ?? null };
  }
  return out;
}

function emptySnapshot(): LlmSettingsSnapshot {
  return { selection: "auto", platformDefaultSelection: "auto", pinnedModels: [], thinking: {} };
}

function cloneSnapshot(snap: LlmSettingsSnapshot): LlmSettingsSnapshot {
  return { ...snap, pinnedModels: [...snap.pinnedModels], thinking: cloneThinking(snap.thinking) };
}

function coordinatorFor(llm: object, revision: number): SaveCoordinator {
  const existing = coordinators.get(llm);
  if (existing && existing.revision === revision) return existing;
  const fresh: SaveCoordinator = {
    revision,
    mutationSeq: 0,
    lastUsedIntentSeq: 0,
    confirmed: emptySnapshot(),
    saveTail: null,
    saveIsDraft: false,
    sessionMutationSeqs: new Map(),
    sessionSaves: new Map(),
    confirmedSession: null,
  };
  coordinators.set(llm, fresh);
  return fresh;
}

function asThinkingMap(raw: unknown): Record<string, ThinkingPref> {
  if (!raw || typeof raw !== "object") return {};
  const out: Record<string, ThinkingPref> = {};
  for (const [modelId, pref] of Object.entries(raw as Record<string, unknown>)) {
    if (!pref || typeof pref !== "object") continue;
    const enabled = (pref as { enabled?: unknown }).enabled;
    if (typeof enabled !== "boolean") continue;
    const effort = (pref as { effort?: unknown }).effort;
    out[modelId] = { enabled, effort: typeof effort === "string" ? effort : null };
  }
  return out;
}

function parseSessionThinking(
  raw: SessionThinkingPayload | null | undefined,
  fallbackSelection?: string | null,
): SessionThinkingPref | null {
  if (!raw || typeof raw !== "object") return null;
  const sel = raw.selection?.trim() || (fallbackSelection !== "auto" ? fallbackSelection : "") || "";
  if (!sel || sel === "auto") return null;
  const enabled = typeof raw.thinking_enabled === "boolean" ? raw.thinking_enabled : undefined;
  const effort = raw.thinking_effort?.trim().toLowerCase() || (raw.thinking_effort === null ? null : undefined);
  return enabled === undefined && effort === undefined ? null : { selection: sel, enabled, effort };
}

function parseSettingsResponse(raw: Record<string, unknown>): LlmSettingsSnapshot {
  const str = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : "auto");
  const pinnedModels = Array.isArray(raw.pinned_models)
    ? raw.pinned_models.filter((id): id is string => typeof id === "string")
    : [];
  return {
    selection: str(raw.default_selection),
    platformDefaultSelection: str(raw.platform_default_selection),
    pinnedModels,
    thinking: asThinkingMap(raw.thinking),
  };
}

export function useModelSelection(options?: UseModelSelectionOptions) {
  const auth = useAuthStore();
  const llm = useLlmStore();
  const loading = ref(false);

  function applyDefaultSnapshot(snapshot: LlmSettingsSnapshot) {
    llm.defaultSelection = snapshot.selection;
    llm.platformDefaultSelection = snapshot.platformDefaultSelection;
    llm.pinnedModels = [...snapshot.pinnedModels];
    llm.defaultThinking = cloneThinking(snapshot.thinking);
  }

  function applySessionState(selection: string | null, thinking: SessionThinkingPref | null, pinned: boolean) {
    llm.sessionSelection = selection;
    llm.sessionThinking = thinking ? { ...thinking } : null;
    llm.sessionPinnedOnServer = pinned;
  }

  function rollbackSession(coord: SaveCoordinator, sid: string) {
    const confirmed = coord.confirmedSession?.sessionId === sid ? coord.confirmedSession : null;
    applySessionState(confirmed?.selection ?? null, confirmed?.thinking ?? null, confirmed?.pinned ?? false);
  }

  function bindSession(sessionId: string) {
    const sid = sessionId.trim();
    if (llm.activeSessionId === sid) return;
    llm.activeSessionId = sid;
    applySessionState(null, null, false);
    llm.sessionHydrated = false;
    llm.lastResolved = null;
    llm.degradedNotice = null;
    coordinatorFor(llm, auth.sessionRevision).confirmedSession = null;
  }

  function hydrateSessionPreferences(prefs: SessionPreferencesPayload | null | undefined, sessionId?: string) {
    const sid = (sessionId || "").trim();
    if (!sid || !llm.activeSessionId || sid !== llm.activeSessionId) return;
    const coord = coordinatorFor(llm, auth.sessionRevision);
    const serverSel = prefs?.selection?.trim() || null;
    const parsed = parseSessionThinking(prefs?.thinking_payload, serverSel);
    const serverThinking = serverSel && parsed?.selection === serverSel ? parsed : !serverSel ? parsed : null;
    coord.confirmedSession = {
      sessionId: sid,
      selection: serverSel ?? llm.sessionSelection,
      thinking: serverSel ? serverThinking : llm.sessionSelection === null ? serverThinking : llm.sessionThinking,
      pinned: Boolean(serverSel),
    };
    llm.sessionHydrated = true;
    if (coord.sessionSaves.has(sid)) return;
    if (serverSel) {
      applySessionState(serverSel, serverThinking, true);
    } else {
      llm.sessionPinnedOnServer = false;
      if (llm.sessionSelection === null) llm.sessionThinking = serverThinking;
    }
  }

  function applySessionPreferenceEvent(payload: SessionUpdatedPayload, sessionId?: string) {
    if (!payload.route_reason || !SESSION_PREFERENCE_REASONS.has(payload.route_reason)) return;
    const sid = (sessionId || "").trim();
    if (!sid || !llm.activeSessionId || sid !== llm.activeSessionId) return;
    const coord = coordinatorFor(llm, auth.sessionRevision);
    if (coord.sessionSaves.has(sid)) return;
    const nextSel = payload.selection?.trim() || llm.sessionSelection;
    if (!nextSel) return;
    const changed = Boolean(payload.selection?.trim()) && llm.sessionSelection !== nextSel;
    const nextThinking = payload.thinking_payload
      ? parseSessionThinking(payload.thinking_payload, nextSel)
      : payload.thinking_payload === null || changed || nextSel === "auto"
        ? null
        : llm.sessionThinking;
    const pinned = Boolean(payload.selection?.trim()) || llm.sessionPinnedOnServer;
    coord.confirmedSession = { sessionId: sid, selection: nextSel, thinking: nextThinking, pinned };
    llm.sessionHydrated = true;
    applySessionState(nextSel, nextThinking, pinned);
  }

  function turnSeedPreferences(): TurnSeedPreferences {
    if (llm.sessionPinnedOnServer) return {};
    const sel = llm.selection || "auto";
    if (sel === "auto") return { selection: "auto" };
    const pref = llm.thinking[sel];
    const seed: TurnSeedPreferences = { selection: sel };
    if (pref?.enabled !== undefined) seed.thinking_enabled = pref.enabled;
    if (pref?.effort) seed.thinking_effort = pref.effort;
    return seed;
  }

  function markSessionPinned(sessionId: string, selection?: string) {
    const sid = sessionId.trim();
    if (!sid || llm.activeSessionId !== sid) return;
    const pinnedSel = selection?.trim() || llm.sessionSelection || llm.defaultSelection || "auto";
    llm.sessionHydrated = true;
    applySessionState(pinnedSel, llm.sessionThinking, true);
    coordinatorFor(llm, auth.sessionRevision).confirmedSession = {
      sessionId: sid,
      selection: pinnedSel,
      thinking: llm.sessionThinking,
      pinned: true,
    };
  }

  function pendingSave(): Promise<boolean> | null {
    const coord = coordinatorFor(llm, auth.sessionRevision);
    const sid = (options?.getSessionId?.() || llm.activeSessionId || "").trim();
    return (sid ? coord.sessionSaves.get(sid) : undefined) ?? (coord.saveIsDraft && !llm.sessionPinnedOnServer ? coord.saveTail : null);
  }

  async function loadSettings() {
    if (!auth.authSessionId) return;
    const revision = auth.sessionRevision;
    loading.value = true;
    try {
      while (true) {
        const inflight = coordinatorFor(llm, revision).saveTail;
        if (!inflight) break;
        await inflight;
        if (revision !== auth.sessionRevision) return;
        if (coordinatorFor(llm, revision).saveTail === inflight) break;
      }
      const startSeq = coordinatorFor(llm, revision).mutationSeq;
      const [settingsRes, modelsRes, providersRes] = await Promise.all([
        apiFetch("/api/auth/llm-settings"),
        apiFetch("/api/auth/llm-models"),
        apiFetch("/api/auth/llm-providers"),
      ]);
      const [settings, models, providers] = await Promise.all(
        [settingsRes, modelsRes, providersRes].map((res) => (res.ok ? res.json() : null)),
      );
      if (revision !== auth.sessionRevision) return;
      llm.hasCredentials = Boolean(
        providers && ((providers.items || []) as Array<{ has_credentials?: boolean }>).some((p) => p.has_credentials),
      );
      if (models) llm.models = models.items || [];
      const coord = coordinatorFor(llm, revision);
      if (settings) {
        const next = parseSettingsResponse(settings as Record<string, unknown>);
        llm.platformDefaultSelection = next.platformDefaultSelection;
        if (startSeq === coord.mutationSeq) {
          coord.confirmed = cloneSnapshot(next);
          applyDefaultSnapshot(next);
        } else {
          coord.confirmed.platformDefaultSelection = next.platformDefaultSelection;
        }
      }
    } catch {
      // Non-blocking startup settings fetch must never surface as an unhandled rejection.
    } finally {
      if (revision === auth.sessionRevision) llm.loaded = true;
      loading.value = false;
    }
  }

  async function refreshModels() {
    if (!auth.authSessionId) return;
    const revision = auth.sessionRevision;
    const res = await apiFetch("/api/auth/llm-models");
    if (!res.ok) throw new Error("model_list_unavailable");
    const { items } = (await res.json()) as { items: LlmModelItem[] };
    if (revision !== auth.sessionRevision) return;
    llm.models = items;
    llm.hasCredentials = items.length > 0;
    const valid = new Set(items.map((model) => model.id));
    llm.pinnedModels = llm.pinnedModels.filter((id) => !id.startsWith("personal:") || valid.has(id));
    if (llm.lastResolved?.selection_id?.startsWith("personal:") && !valid.has(llm.lastResolved.selection_id)) {
      llm.lastResolved = null;
    }
  }

  async function persistSnapshot(
    snapshot: LlmSettingsSnapshot,
    seq: number,
    revision: number,
    notifyError = true,
  ): Promise<boolean> {
    if (!auth.authSessionId || revision !== auth.sessionRevision) return false;
    const fail = () => {
      if (revision !== auth.sessionRevision) return false;
      const coord = coordinatorFor(llm, revision);
      if (seq === coord.mutationSeq) {
        applyDefaultSnapshot(coord.confirmed);
        if (notifyError) options?.onSaveError?.();
      }
      return false;
    };
    try {
      const res = await apiFetch("/api/auth/llm-settings", {
        method: "POST",
        body: JSON.stringify({
          default_selection: snapshot.selection,
          pinned_models: snapshot.pinnedModels,
          thinking: snapshot.thinking,
        }),
      });
      if (!res.ok || revision !== auth.sessionRevision) return fail();
      const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
      if (revision !== auth.sessionRevision) return false;
      const confirmed = body ? parseSettingsResponse(body) : snapshot;
      if (body && body.platform_default_selection === undefined) {
        confirmed.platformDefaultSelection = llm.platformDefaultSelection;
      }
      const coord = coordinatorFor(llm, revision);
      coord.confirmed = cloneSnapshot(confirmed);
      if (seq === coord.mutationSeq) applyDefaultSnapshot(confirmed);
      return true;
    } catch {
      return fail();
    }
  }

  function enqueueLastUsedSave(
    nextSelection: string,
    patch: LlmChoicePatch,
    revision: number,
    isDraft: boolean,
  ): Promise<boolean> {
    const coord = coordinatorFor(llm, revision);
    llm.defaultSelection = nextSelection;
    if (nextSelection !== "auto" && (patch.thinkingEnabled !== undefined || patch.thinkingEffort !== undefined)) {
      const current = llm.defaultThinking[nextSelection];
      llm.defaultThinking = {
        ...llm.defaultThinking,
        [nextSelection]: {
          enabled: patch.thinkingEnabled ?? current?.enabled ?? true,
          effort: patch.thinkingEffort !== undefined ? patch.thinkingEffort : current?.effort,
        },
      };
    }
    const seq = ++coord.mutationSeq;
    const snapshot: LlmSettingsSnapshot = {
      selection: llm.defaultSelection,
      platformDefaultSelection: llm.platformDefaultSelection,
      pinnedModels: [...llm.pinnedModels],
      thinking: cloneThinking(llm.defaultThinking),
    };
    const prev = coord.saveTail;
    const current = prev
      ? prev.catch(() => false).then(() => persistSnapshot(snapshot, seq, revision, isDraft))
      : persistSnapshot(snapshot, seq, revision, isDraft);
    coord.saveTail = current;
    coord.saveIsDraft = isDraft;
    void current.finally(() => {
      if (coord.saveTail === current) {
        coord.saveTail = null;
        coord.saveIsDraft = false;
      }
    });
    return current;
  }

  function applyLlmChoice(patch: LlmChoicePatch, choiceOptions?: ApplyLlmChoiceOptions): Promise<boolean> {
    if (!auth.authSessionId) return Promise.resolve(false);
    const revision = auth.sessionRevision;
    const coord = coordinatorFor(llm, revision);
    const updateLastUsed = choiceOptions?.updateLastUsed ?? true;
    const intentSeq = updateLastUsed ? ++coord.lastUsedIntentSeq : 0;
    const sid = (options?.getSessionId?.() || "").trim();
    const nextSel = patch.selection?.trim() || llm.selection || "auto";
    if (!sid || llm.activeSessionId !== sid) {
      return enqueueLastUsedSave(nextSel, patch, revision, true);
    }

    const effort = patch.thinkingEffort?.trim().toLowerCase() || "";
    const hasThinkingPatch = patch.thinkingEnabled !== undefined || Boolean(effort);
    const selectionChanged = patch.selection !== undefined && nextSel !== llm.sessionSelection;
    const prevThinking = llm.sessionThinking?.selection === nextSel ? llm.sessionThinking : null;
    const nextThinking: SessionThinkingPref | null =
      nextSel === "auto"
        ? null
        : hasThinkingPatch
          ? {
              selection: nextSel,
              enabled: patch.thinkingEnabled ?? prevThinking?.enabled ?? llm.defaultThinking[nextSel]?.enabled ?? true,
              effort: effort || prevThinking?.effort || llm.defaultThinking[nextSel]?.effort || null,
            }
          : selectionChanged
            ? null
            : llm.sessionThinking;

    if (coord.confirmedSession?.sessionId !== sid) {
      coord.confirmedSession = {
        sessionId: sid,
        selection: llm.sessionSelection,
        thinking: llm.sessionThinking,
        pinned: llm.sessionPinnedOnServer,
      };
    }
    const seq = (coord.sessionMutationSeqs.get(sid) ?? 0) + 1;
    coord.sessionMutationSeqs.set(sid, seq);

    const hasPersisted = llm.sessionPinnedOnServer || Boolean(options?.isSessionPersisted?.());
    if (!hasPersisted) {
      // Uncreated draft: hold locally until the first POST /turns persists it.
      applySessionState(nextSel, nextThinking, false);
      if (!updateLastUsed) {
        coord.confirmedSession = { sessionId: sid, selection: nextSel, thinking: nextThinking, pinned: false };
        return Promise.resolve(true);
      }
      return enqueueLastUsedSave(nextSel, patch, revision, true).then((ok) => {
        if (revision !== auth.sessionRevision) return ok;
        if (ok) {
          coord.confirmedSession = { sessionId: sid, selection: nextSel, thinking: nextThinking, pinned: false };
        } else if (llm.activeSessionId === sid && seq === coord.sessionMutationSeqs.get(sid) && !llm.sessionPinnedOnServer) {
          rollbackSession(coord, sid);
        }
        return ok;
      });
    }

    const attachSelection = patch.selection !== undefined || (!llm.sessionPinnedOnServer && llm.sessionHydrated);
    applySessionState(nextSel, nextThinking, llm.sessionPinnedOnServer);
    const body: SessionPreferencesInput = { project_id: options?.getProjectId?.() ?? null };
    if (attachSelection) body.selection = nextSel;
    if (nextSel !== "auto") {
      if (patch.thinkingEnabled !== undefined) body.thinking_enabled = patch.thinkingEnabled;
      if (effort) body.thinking_effort = effort;
    }

    const runPatch = async (): Promise<boolean> => {
      if (!auth.authSessionId || revision !== auth.sessionRevision) return false;
      const res = await updateSessionPreferences(sid, body);
      if (revision !== auth.sessionRevision) return false;
      const isLatest = llm.activeSessionId === sid && seq === coord.sessionMutationSeqs.get(sid);
      if (!res.ok) {
        if (isLatest) {
          rollbackSession(coord, sid);
          options?.onSaveError?.();
        }
        return false;
      }
      const confirmedSel = res.data.selection?.trim() || (attachSelection ? nextSel : null);
      const confirmedThinking = parseSessionThinking(res.data.thinking_payload, confirmedSel);
      if (isLatest) {
        coord.confirmedSession = {
          sessionId: sid,
          selection: confirmedSel,
          thinking: confirmedThinking,
          pinned: Boolean(confirmedSel),
        };
        llm.sessionHydrated = true;
        applySessionState(confirmedSel, confirmedThinking, Boolean(confirmedSel));
      }
      if (updateLastUsed && confirmedSel && intentSeq === coord.lastUsedIntentSeq) {
        void enqueueLastUsedSave(confirmedSel, patch, revision, false);
      }
      return true;
    };

    const prevTail = coord.sessionSaves.get(sid);
    const currentTail = prevTail ? prevTail.catch(() => false).then(runPatch) : runPatch();
    coord.sessionSaves.set(sid, currentTail);
    void currentTail.finally(() => {
      if (coord.sessionSaves.get(sid) === currentTail) coord.sessionSaves.delete(sid);
    });
    return currentTail;
  }

  function selectModel(selection: string, choiceOptions?: ApplyLlmChoiceOptions): Promise<boolean> {
    return applyLlmChoice({ selection }, choiceOptions);
  }

  function handleStateUpdate(
    payload: Record<string, unknown>,
    source: "query_started" | "state_update" = "state_update",
  ) {
    // 新一轮开始才清降级提示：一轮内的其他 state_update（如 mode 变更）不该把它抹掉。
    if (source === "query_started") llm.degradedNotice = null;
    const resolved = payload.resolved_model as Record<string, unknown> | undefined;
    if (resolved?.model_id) {
      llm.lastResolved = {
        model_id: String(resolved.model_id),
        ...(resolved.selection_id ? { selection_id: String(resolved.selection_id) } : {}),
        route_reason: String(resolved.route_reason || ""),
        was_auto: Boolean(resolved.was_auto),
      };
    }
    const degraded = payload.degraded_from as Record<string, unknown> | undefined;
    if (degraded?.model_id && resolved?.model_id) {
      llm.degradedNotice = {
        from: String(degraded.selection_id ?? degraded.model_id),
        to: String(resolved.selection_id ?? resolved.model_id),
      };
    }
  }

  return {
    llm,
    loading,
    loadSettings,
    refreshModels,
    selectModel,
    applyLlmChoice,
    bindSession,
    hydrateSessionPreferences,
    applySessionPreferenceEvent,
    turnSeedPreferences,
    markSessionPinned,
    pendingSave,
    handleStateUpdate,
  };
}
