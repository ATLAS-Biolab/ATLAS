import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import { useAuthStore } from "@/stores/auth";

export type ResolvedModel = {
  model_id: string;
  selection_id?: string;
  route_reason: string;
  was_auto: boolean;
};

/** 上游故障导致的运行期换模；降级必须对用户可见。 */
export type DegradedNotice = {
  from: string;
  to: string;
};

export type ThinkingPref = {
  enabled: boolean;
  effort?: string | null;
};

export type SessionThinkingPref = {
  selection: string;
  enabled?: boolean;
  effort?: string | null;
};

export type LlmModelItem = {
  id: string;
  model_id?: string;
  credential_source?: "personal" | "platform";
  display_name: string;
  provider_id?: string;
  provider_label?: string;
  /** Empty / omitted = undeclared (treat as image-capable). */
  input_modalities?: string[];
  thinking_supported?: boolean;
  thinking_efforts?: string[];
  thinking_default_enabled?: boolean;
  thinking_default_effort?: string | null;
};

export const useLlmStore = defineStore("llm", () => {
  // User-scoped Last Used preferences (seed brand-new drafts only; never mutate pinned sessions).
  const defaultSelection = ref("auto");
  const defaultThinking = ref<Record<string, ThinkingPref>>({});
  const platformDefaultSelection = ref("auto");
  const pinnedModels = ref<string[]>([]);

  // Active session-scoped binding (hydrated from stream.snapshot / PATCH / session.updated).
  const activeSessionId = ref("");
  const sessionSelection = ref<string | null>(null);
  const sessionThinking = ref<SessionThinkingPref | null>(null);
  const sessionPinnedOnServer = ref(false);
  const sessionHydrated = ref(false);

  const selection = computed({
    get: () => sessionSelection.value ?? defaultSelection.value,
    set: (value: string) => {
      if (activeSessionId.value && sessionSelection.value !== null) {
        sessionSelection.value = value;
      } else {
        defaultSelection.value = value;
      }
    },
  });

  const thinking = computed<Record<string, ThinkingPref>>(() => {
    const override = sessionThinking.value;
    if (!override?.selection || override.selection === "auto") {
      return defaultThinking.value;
    }
    const base = defaultThinking.value[override.selection];
    return {
      ...defaultThinking.value,
      [override.selection]: {
        enabled: override.enabled ?? base?.enabled ?? true,
        effort: override.effort !== undefined ? override.effort : (base?.effort ?? null),
      },
    };
  });

  const models = ref<LlmModelItem[]>([]);
  const lastResolved = ref<ResolvedModel | null>(null);
  const degradedNotice = ref<DegradedNotice | null>(null);
  const hasCredentials = ref(false);
  const loaded = ref(false);
  const auth = useAuthStore();
  watch(
    () => auth.sessionRevision,
    () => {
      defaultSelection.value = "auto";
      defaultThinking.value = {};
      platformDefaultSelection.value = "auto";
      pinnedModels.value = [];
      activeSessionId.value = "";
      sessionSelection.value = null;
      sessionThinking.value = null;
      sessionPinnedOnServer.value = false;
      sessionHydrated.value = false;
      models.value = [];
      lastResolved.value = null;
      degradedNotice.value = null;
      hasCredentials.value = false;
      loaded.value = false;
    },
    { flush: "sync" },
  );
  return {
    selection,
    thinking,
    defaultSelection,
    defaultThinking,
    platformDefaultSelection,
    activeSessionId,
    sessionSelection,
    sessionThinking,
    sessionPinnedOnServer,
    sessionHydrated,
    pinnedModels,
    models,
    lastResolved,
    degradedNotice,
    hasCredentials,
    loaded,
  };
});
