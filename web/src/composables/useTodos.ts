import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { useAuthStore } from "@/stores/auth";
import { t } from "@/i18n";

export type TodoStatus = "pending" | "in_progress" | "completed" | "cancelled";

export interface TodoItem {
  id: string;
  title: string;
  status: TodoStatus;
  created_at: string;
  updated_at: string;
}

export function useTodos() {
  const auth = useAuthStore();
  const items = ref<TodoItem[]>([]);
  const loading = ref(false);
  const error = ref("");
  let currentSessionId: string | null | undefined;
  let requestSeq = 0;

  function scopedUrl(sessionId?: string | null): string | null {
    if (!sessionId) return null;
    return `/api/todos?session_id=${encodeURIComponent(sessionId)}`;
  }

  async function refresh(sessionId?: string | null) {
    if (sessionId !== undefined) currentSessionId = sessionId;
    if (!auth.authSessionId) return;
    const url = scopedUrl(currentSessionId);
    if (!url) {
      items.value = [];
      error.value = "";
      loading.value = false;
      return;
    }
    const seq = ++requestSeq;
    loading.value = true;
    error.value = "";
    try {
      const res = await apiFetch(url, {
        auth: false,
        headers: { Authorization: `Bearer ${auth.authSessionId}` },
      });
      if (seq !== requestSeq) return;
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(String(body.detail || t("common.error.loadTodos")));
      }
      const data = (await res.json()) as { items?: TodoItem[] };
      if (seq !== requestSeq) return;
      items.value = Array.isArray(data.items) ? data.items : [];
    } catch (exc) {
      if (seq !== requestSeq) return;
      items.value = [];
      error.value = exc instanceof Error ? exc.message : t("common.error.loadTodos");
    } finally {
      if (seq === requestSeq) loading.value = false;
    }
  }

  function setTodos(next: TodoItem[]) {
    requestSeq += 1;
    items.value = Array.isArray(next) ? [...next] : [];
    error.value = "";
    loading.value = false;
  }

  function clear() {
    requestSeq += 1;
    items.value = [];
    error.value = "";
    currentSessionId = undefined;
  }

  return { items, loading, error, refresh, setTodos, clear };
}
