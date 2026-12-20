import { computed, ref } from "vue";
import { apiFetch } from "@/api/client";

export type InsightCategory = "pitfall_overlap" | "conflict_detected" | "loop_ready";

export interface InsightEvidenceLink {
  label: string;
  href: string;
}

export interface AssistantInsight {
  id: string;
  category: InsightCategory;
  title: string;
  body: string;
  evidence_links: InsightEvidenceLink[];
  loop_id: string | null;
  state: "pending" | "opened" | "dismissed" | "expired";
  created_at: string;
  expires_at: string;
}

// Shared reactive state so the sidebar unread dot clears immediately when /assistant opens.
const pendingInsight = ref<AssistantInsight | null>(null);

export function __resetAssistantInsightForTests(): void {
  pendingInsight.value = null;
}

export function useAssistantInsight() {
  const hasUnread = computed(() => pendingInsight.value !== null);

  async function refresh(): Promise<AssistantInsight | null> {
    try {
      const res = await apiFetch("/api/assistant/insight");
      if (!res.ok) return pendingInsight.value;
      const data = (await res.json()) as { insight?: AssistantInsight | null };
      pendingInsight.value = data.insight ?? null;
    } catch {
      // Quiet background check: network hiccups must never disrupt navigation.
    }
    return pendingInsight.value;
  }

  async function markSeen(): Promise<void> {
    const current = pendingInsight.value ?? (await refresh());
    if (!current) return;
    pendingInsight.value = null;
    try {
      await apiFetch(`/api/assistant/insight/${encodeURIComponent(current.id)}/open`, {
        method: "POST",
      });
    } catch {
      // Best-effort read receipt; proactive message is already in the thread.
    }
  }

  return { insight: pendingInsight, hasUnread, refresh, markSeen };
}
