import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  __resetAssistantInsightForTests,
  useAssistantInsight,
  type AssistantInsight,
} from "./useAssistantInsight";

const SAMPLE_INSIGHT: AssistantInsight = {
  id: "ins_1",
  category: "pitfall_overlap",
  title: "Compound X hERG risk",
  body: "Kinase A docking flagged hERG IC50=0.8uM for Compound X.",
  evidence_links: [{ label: "Kinase A / Docking", href: "/agent?project=p1&session=s1" }],
  loop_id: "loop_1",
  state: "pending",
  created_at: "2026-11-20T08:00:00Z",
  expires_at: "2026-11-27T08:00:00Z",
};

afterEach(() => {
  __resetAssistantInsightForTests();
  vi.restoreAllMocks();
});

describe("useAssistantInsight", () => {
  it("tracks sidebar unread state and clears it once /assistant marks it seen", async () => {
    setActivePinia(createPinia());
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ insight: SAMPLE_INSIGHT }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ insight: { ...SAMPLE_INSIGHT, state: "opened" } }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const state = useAssistantInsight();
    expect(state.hasUnread.value).toBe(false);

    await state.refresh();
    expect(state.hasUnread.value).toBe(true);
    expect(state.insight.value?.id).toBe("ins_1");

    await state.markSeen();
    expect(state.hasUnread.value).toBe(false);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/assistant/insight/ins_1/open",
      expect.objectContaining({ method: "POST" }),
    );
  });
});
