import { ref } from "vue";
import {
  previewKindFromPath,
  usesHeadTextPreview,
  usesTextPreview,
} from "@/lib/previewKind";
import { fetchWorkspaceText, type TextTruncation } from "@/lib/workspaceText";
import { useAuthStore } from "@/stores/auth";
import { t } from "@/i18n";

export interface FileScope {
  projectId?: string | null;
  sessionId?: string | null;
}

/** Filesystem REST: project workspace XOR daily session. Never send a project chat as session_id. */
export function resolveFileScope(options: {
  projectId?: string | null;
  sessionId?: string | null;
  bootstrapping?: boolean;
}): FileScope {
  const projectId = options.projectId || null;
  if (projectId) {
    return { projectId, sessionId: null };
  }
  if (options.bootstrapping) {
    return { projectId: null, sessionId: null };
  }
  return { projectId: null, sessionId: options.sessionId || null };
}

/** Todo / artifact / HPC indexes are per chat session, including chats inside a project. */
export function resolveChatIndexId(options: {
  sessionId?: string | null;
  bootstrapping?: boolean;
}): string | null {
  if (options.bootstrapping && !options.sessionId) return null;
  return options.sessionId || null;
}

/** How long file_tree.reveal keeps a non-selected row highlighted. */
const REVEAL_HIGHLIGHT_MS = 2000;

export function useFilePreview() {
  const auth = useAuthStore();
  const previewPath = ref<string | null>(null);
  const previewContent = ref("");
  const previewTruncation = ref<TextTruncation | null>(null);
  const revealPath = ref<string | null>(null);
  const loading = ref(false);
  const error = ref("");
  let requestSeq = 0;
  let abortController: AbortController | null = null;
  let revealClearTimer: ReturnType<typeof setTimeout> | null = null;

  function clearRevealPath() {
    if (revealClearTimer) {
      clearTimeout(revealClearTimer);
      revealClearTimer = null;
    }
    revealPath.value = null;
  }

  async function loadPreview(path: string, scope?: FileScope) {
    if (!auth.authSessionId || !path) return;
    const seq = ++requestSeq;
    abortController?.abort();
    abortController = new AbortController();
    loading.value = true;
    error.value = "";
    previewPath.value = path;
    previewContent.value = "";
    previewTruncation.value = null;
    // Selecting/opening a file ends the temporary reveal highlight so the tree
    // never shows two persistent "active" rows.
    if (revealPath.value && revealPath.value !== path) {
      clearRevealPath();
    }
    // Binary viewers load their own bytes in PreviewPane.
    const kind = previewKindFromPath(path);
    if (!usesTextPreview(kind)) {
      if (seq === requestSeq) {
        loading.value = false;
        abortController = null;
      }
      return;
    }
    try {
      const result = await fetchWorkspaceText({
        path,
        scope,
        authToken: auth.authSessionId,
        mode: usesHeadTextPreview(kind) ? "head" : "auto",
        signal: abortController.signal,
      });
      if (seq !== requestSeq) return;
      previewContent.value = result.text;
      previewTruncation.value = result.truncation;
    } catch (exc) {
      if (seq !== requestSeq || (exc instanceof DOMException && exc.name === "AbortError")) return;
      previewContent.value = "";
      error.value = (exc instanceof Error && exc.message) || t("common.error.preview");
    } finally {
      if (seq === requestSeq) {
        loading.value = false;
        abortController = null;
      }
    }
  }

  function setRevealPath(path: string) {
    revealPath.value = path;
    if (revealClearTimer) clearTimeout(revealClearTimer);
    // Reveal is a locate flash, not a second selection — auto-expire.
    revealClearTimer = setTimeout(() => {
      if (revealPath.value === path) revealPath.value = null;
      revealClearTimer = null;
    }, REVEAL_HIGHLIGHT_MS);
  }

  function clearPreview() {
    previewPath.value = null;
    previewContent.value = "";
    previewTruncation.value = null;
    error.value = "";
    clearRevealPath();
  }

  return {
    previewPath,
    previewContent,
    previewTruncation,
    revealPath,
    loading,
    error,
    loadPreview,
    setRevealPath,
    clearRevealPath,
    clearPreview,
  };
}
