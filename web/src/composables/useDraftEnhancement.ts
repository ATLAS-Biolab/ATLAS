import { onUnmounted, ref, shallowRef } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { applyDraftUpdates, type DraftSnapshot, type DraftTextUpdate } from "@/lib/draftEditor";

export interface DraftEnhancementResult {
  draft_revision: number;
  updates: DraftTextUpdate[];
}

export function useDraftEnhancement(options: {
  read: () => DraftSnapshot | null;
  scope: () => { session_id: string | null; project_id: string | null; model_selection: string };
  afterApply: () => void;
}) {
  const loading = ref(false);
  const error = ref("");
  const undoState = shallowRef<{ original: DraftSnapshot; applied: string } | null>(null);
  let controller: AbortController | null = null;
  let sequence = 0;
  let fingerprint = "";
  let applying = false;

  function dismiss() {
    sequence++;
    controller?.abort();
    controller = null;
    loading.value = false;
    error.value = "";
  }

  function invalidate() {
    if (applying) return;
    if (!loading.value && !error.value && undoState.value === null && !controller) {
      fingerprint = "";
      return;
    }
    const next = options.read()?.fingerprint ?? "";
    if (next === fingerprint) return;
    fingerprint = next;
    dismiss();
    undoState.value = null;
  }

  async function enhance() {
    const snapshot = options.read();
    if (!snapshot || !snapshot.parts.some((p) => p.type === "text" && p.text?.trim())) return;
    dismiss();
    undoState.value = null;
    fingerprint = snapshot.fingerprint;
    const revision = ++sequence;
    controller = new AbortController();
    const signal = controller.signal;
    loading.value = true;
    try {
      const response = await apiFetch("/api/composer/enhance-draft", {
        method: "POST",
        signal,
        json: { ...options.scope(), draft_revision: revision,
          parts: snapshot.parts.map((part) => part.type === "text"
            ? { id: part.id, type: part.type, text: part.text || "" }
            : { id: part.id, type: part.type, label: part.label || "" }) },
      });
      const body = await response.json();
      if (!response.ok) {
        const code = body.error?.code ?? body.detail?.code;
        const known = ["invalid", "unavailable", "timeout", "failed"];
        const name = known.find((item) => code === `draft_enhancement_${item}`) ?? "failed";
        throw new Error(t(`chat.composer.enhance.errors.${name}`));
      }
      if (signal.aborted || sequence !== revision || options.read()?.fingerprint !== fingerprint) return;
      const result = body as DraftEnhancementResult;
      const ids = snapshot.parts.filter((p) => p.type === "text").map((p) => p.id);
      if (result.draft_revision !== revision || !Array.isArray(result.updates) ||
        result.updates.length !== ids.length || result.updates.some((p, i) =>
          p.id !== ids[i] || typeof p.text !== "string")) {
        throw new Error(t("chat.composer.enhance.errors.failed"));
      }
      applyResult(snapshot, result);
    } catch (cause) {
      if (!signal.aborted && sequence === revision) {
        const knownMessages = ["invalid", "unavailable", "timeout", "failed"]
          .map((name) => t(`chat.composer.enhance.errors.${name}`));
        error.value = cause instanceof Error && knownMessages.includes(cause.message)
          ? cause.message : t("chat.composer.enhance.errors.failed");
      }
    } finally {
      if (sequence === revision) loading.value = false;
    }
  }

  function applyResult(snapshot: DraftSnapshot, result: DraftEnhancementResult) {
    if (options.read()?.fingerprint !== snapshot.fingerprint) { invalidate(); return; }
    const changed = result.updates.some((update) =>
      snapshot.parts.find((part) => part.id === update.id)?.text !== update.text);
    if (!changed) return;
    applying = true;
    try {
      if (!applyDraftUpdates(snapshot, result.updates)) return;
      options.afterApply();
      fingerprint = options.read()?.fingerprint ?? "";
      undoState.value = { original: snapshot, applied: fingerprint };
    } finally { applying = false; }
  }

  function undo() {
    const state = undoState.value;
    if (!state || options.read()?.fingerprint !== state.applied) { invalidate(); return; }
    applying = true;
    try {
      const updates = state.original.parts.filter((p) => p.type === "text")
        .map((p) => ({ id: p.id, text: p.text || "" }));
      if (applyDraftUpdates(state.original, updates)) options.afterApply();
      fingerprint = options.read()?.fingerprint ?? "";
      undoState.value = null;
    } finally { applying = false; }
  }

  onUnmounted(dismiss);
  return { loading, error, undoState, enhance, undo, dismiss, invalidate };
}
