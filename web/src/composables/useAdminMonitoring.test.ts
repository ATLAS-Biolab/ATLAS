import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  activityLabel,
  activityTone,
  buildSessionThread,
  formatLatencyMs,
  formatRunMeta,
  matchRunForRound,
  messageKind,
  resolvedToolName,
  rowLabel,
  subagentLinks,
} from "@/components/admin/sessionHistory";
import {
  useAdminMonitoring,
  type AdminMessageRow,
  type AdminRunRow,
} from "@/composables/useAdminMonitoring";

function makeMsg(overrides: Partial<AdminMessageRow>): AdminMessageRow {
  return {
    id: "m1",
    session_id: "web_000000000001",
    message_type: "user_input",
    content: "",
    display_content: "",
    tool_name: null,
    tool_params: null,
    tool_result: null,
    tool_call_id: null,
    tool_calls: null,
    display_style: "default",
    is_error: false,
    llm_mode: null,
    original_role: null,
    metadata: {},
    message_index: 0,
    llm_call_seq: 0,
    created_at: "2026-12-01T00:00:00+00:00",
    ...overrides,
  };
}

function makeRun(overrides: Partial<AdminRunRow>): AdminRunRow {
  return {
    run_id: "run_1",
    session_id: "web_000000000001",
    kind: "query",
    agent_id: null,
    parent_run_id: null,
    parent_session_id: null,
    state: "done",
    trigger_source: "user",
    started_at: "2026-12-01T00:00:00+00:00",
    ended_at: "2026-12-01T00:00:02+00:00",
    duration_ms: 2000,
    elapsed_seconds: 2,
    outcome_reason: "",
    user_message_id: null,
    last_message_index: 0,
    ...overrides,
  };
}

describe("useAdminMonitoring", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => vi.unstubAllGlobals());

  it("asks the server for the selected kind and state filter", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ items: [], total: 0 })));
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    await monitoring.fetchSessions();
    monitoring.sessionKind.value = "assistant";
    monitoring.stateFilter.value = "failed";
    await monitoring.fetchSessions();
    const urls = fetchMock.mock.calls.map((call) => String((call as unknown[])[0]));
    expect(urls[0]).toContain("kind=chat");
    expect(urls[0]).not.toContain("state=");
    expect(urls[1]).toContain("kind=assistant");
    expect(urls[1]).toContain("state=failed");
  });

  it("prepends earlier messages via before_index without duplicates", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            session: {
              id: "web_000000000001",
              user_id: "u1",
              title: "s",
              parent_session_id: null,
              created_at: "2026-12-01T00:00:00+00:00",
              updated_at: "2026-12-01T00:00:00+00:00",
            },
            items: [makeMsg({ id: "m2", message_index: 2 })],
            total: 2,
            has_more: true,
            oldest_index: 2,
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [
              makeMsg({ id: "m1", message_index: 1 }),
              makeMsg({ id: "m2", message_index: 2 }),
            ],
            total: 2,
            has_more: false,
            oldest_index: 1,
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    await monitoring.openSessionHistory("web_000000000001");
    await monitoring.loadEarlierMessages();
    expect(monitoring.messages.value.map((m) => m.id)).toEqual(["m1", "m2"]);
    expect(monitoring.hasMore.value).toBe(false);
    expect(String(fetchMock.mock.calls[1]![0])).toContain("before_index=2");
  });

  it("keeps loaded messages intact when loadEarlierMessages fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [makeMsg({ id: "m2", message_index: 2 })],
            total: 5,
            has_more: true,
            oldest_index: 2,
          }),
        ),
      )
      .mockResolvedValueOnce(new Response("boom", { status: 500 }));
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    await monitoring.openSessionHistory("web_000000000001");
    await monitoring.loadEarlierMessages();
    expect(monitoring.messages.value.map((m) => m.id)).toEqual(["m2"]);
    expect(monitoring.messagesError.value).toBe("");
    expect(monitoring.loadMoreError.value).toContain("500");
    expect(monitoring.hasMore.value).toBe(true);
  });

  it("cancels in-flight message and detail requests on closeDrawer", async () => {
    let resolveMessages!: (res: Response) => void;
    let resolveDetail!: (res: Response) => void;
    const fetchMock = vi
      .fn()
      .mockReturnValueOnce(new Promise<Response>((r) => (resolveMessages = r)))
      .mockReturnValueOnce(new Promise<Response>((r) => (resolveDetail = r)));
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    const openPromise = monitoring.openSessionHistory("web_a");
    const detailPromise = monitoring.loadMessageDetail(
      makeMsg({ id: "m1", hydrated: false, content_omitted: true }),
    );
    monitoring.closeDrawer();
    expect(monitoring.drawerVisible.value).toBe(false);
    expect(monitoring.messagesLoading.value).toBe(false);
    expect(monitoring.detailsById.value).toEqual({});
    resolveMessages(new Response(JSON.stringify({ items: [makeMsg({ id: "ma" })], total: 1 })));
    resolveDetail(new Response(JSON.stringify(makeMsg({ id: "m1", hydrated: true, content: "x" }))));
    await Promise.all([openPromise, detailPromise]);
    expect(monitoring.messages.value).toEqual([]);
    expect(monitoring.detailsById.value).toEqual({});
  });

  it("ignores stale responses when switching sessions quickly", async () => {
    let resolveFirst!: (res: Response) => void;
    const fetchMock = vi
      .fn()
      .mockReturnValueOnce(new Promise<Response>((r) => (resolveFirst = r)))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            session: {
              id: "web_b",
              user_id: "u1",
              title: "B",
              parent_session_id: null,
              created_at: "2026-12-01T00:00:00+00:00",
              updated_at: "2026-12-01T00:00:00+00:00",
            },
            items: [makeMsg({ id: "mb", session_id: "web_b" })],
            total: 1,
            has_more: false,
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    const p1 = monitoring.openSessionHistory("web_a");
    await monitoring.openSessionHistory("web_b");
    resolveFirst(
      new Response(
        JSON.stringify({
          session: {
            id: "web_a",
            user_id: "u1",
            title: "A",
            parent_session_id: null,
            created_at: "2026-12-01T00:00:00+00:00",
            updated_at: "2026-12-01T00:00:00+00:00",
          },
          items: [makeMsg({ id: "ma", session_id: "web_a" })],
          total: 1,
          has_more: false,
        }),
      ),
    );
    await p1;
    expect(monitoring.sessionInfo.value?.id).toBe("web_b");
    expect(monitoring.messages.value.map((m) => m.id)).toEqual(["mb"]);
  });

  it("hydrates per-message details concurrently, caches, skips complete rows, supports force retry, and drops stale per-id responses", async () => {
    const slim = makeMsg({ id: "m1", hydrated: false, content_omitted: true });
    const full1 = makeMsg({ id: "m1", hydrated: true, content: "full body" });
    const full2 = makeMsg({ id: "m1", hydrated: true, content: "refreshed body" });
    const complete = makeMsg({
      id: "m_short",
      message_type: "user_input",
      content: "hi",
      content_omitted: false,
      metadata_omitted: false,
      has_tool_calls: false,
      has_reasoning: false,
      has_images: false,
      hydrated: false,
    });
    const metaOmitted = makeMsg({
      id: "m_meta",
      message_type: "assistant_response",
      content: "ok",
      content_omitted: false,
      metadata_omitted: true,
      has_tool_calls: false,
      has_reasoning: false,
      has_images: false,
      hydrated: false,
    });
    const mA = makeMsg({ id: "mA", hydrated: false, content_omitted: true });
    const mB = makeMsg({ id: "mB", hydrated: false, content_omitted: true });
    let resolveA!: (res: Response) => void;
    let resolveAStale!: (res: Response) => void;
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ items: [slim, complete, metaOmitted, mA, mB], total: 5, has_more: false }),
        ),
      )
      .mockResolvedValueOnce(new Response("err", { status: 502 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(full1)))
      .mockResolvedValueOnce(new Response(JSON.stringify(full2)))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ ...metaOmitted, hydrated: true, metadata_omitted: false, metadata: { extra: 1 } }),
        ),
      )
      .mockReturnValueOnce(new Promise<Response>((r) => (resolveA = r)))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...mB, hydrated: true, content: "B" })))
      .mockReturnValueOnce(new Promise<Response>((r) => (resolveAStale = r)))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ...mA, hydrated: true, content: "A2" })));
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    await monitoring.openSessionHistory("web_000000000001");

    // Hydration failure records per-id error and keeps hydrated=false.
    await monitoring.loadMessageDetail(slim);
    expect(monitoring.detailsById.value.m1?.error).toContain("502");
    expect(monitoring.detailsById.value.m1?.msg.hydrated).toBe(false);

    // Retry hydrates and caches.
    await monitoring.loadMessageDetail(slim, true);
    expect(monitoring.detailsById.value.m1?.msg.content).toBe("full body");
    await monitoring.loadMessageDetail(slim);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // Force bypasses cache.
    await monitoring.loadMessageDetail(slim, true);
    expect(monitoring.detailsById.value.m1?.msg.content).toBe("refreshed body");
    expect(fetchMock).toHaveBeenCalledTimes(4);

    // Already-complete short user message skips network request.
    await monitoring.loadMessageDetail(complete);
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(monitoring.detailsById.value.m_short?.msg.hydrated).toBe(true);

    // Short message with stripped metadata still fetches full row.
    await monitoring.loadMessageDetail(metaOmitted);
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(monitoring.detailsById.value.m_meta?.msg.metadata).toEqual({ extra: 1 });

    // Two distinct messages hydrate concurrently without cancelling each other.
    const pA = monitoring.loadMessageDetail(mA);
    await monitoring.loadMessageDetail(mB);
    expect(monitoring.detailsById.value.mB?.msg.content).toBe("B");
    expect(monitoring.detailsById.value.mA?.loading).toBe(true);
    resolveA(new Response(JSON.stringify({ ...mA, hydrated: true, content: "A1" })));
    await pA;
    expect(monitoring.detailsById.value.mA?.msg.content).toBe("A1");
    expect(monitoring.detailsById.value.mB?.msg.content).toBe("B");

    // Stale force-refresh response for the same id is ignored.
    const pStale = monitoring.loadMessageDetail(mA, true);
    await monitoring.loadMessageDetail(mA, true);
    resolveAStale(new Response(JSON.stringify({ ...mA, hydrated: true, content: "STALE" })));
    await pStale;
    expect(monitoring.detailsById.value.mA?.msg.content).toBe("A2");
  });

  it("soft-refreshes drawer without clearing messages and records runCount", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [makeMsg({ id: "m1" })],
            total: 1,
            has_more: false,
            runs: [makeRun({ run_id: "r1" })],
            run_count: 140,
            subagent_count: 12,
          }),
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [makeMsg({ id: "m1" }), makeMsg({ id: "m2", message_index: 1 })],
            total: 2,
            has_more: false,
            runs: [makeRun({ run_id: "r1" })],
            run_count: 141,
            subagent_count: 12,
          }),
        ),
      );
    vi.stubGlobal("fetch", fetchMock);
    const monitoring = useAdminMonitoring();
    await monitoring.openSessionHistory("web_000000000001");
    expect(monitoring.runCount.value).toBe(140);
    expect(monitoring.subagentCount.value).toBe(12);
    const refreshPromise = monitoring.refreshSessionHistory();
    expect(monitoring.refreshing.value).toBe(true);
    expect(monitoring.messagesLoading.value).toBe(false);
    expect(monitoring.messages.value.length).toBe(1);
    await refreshPromise;
    expect(monitoring.messages.value.length).toBe(2);
    expect(monitoring.runCount.value).toBe(141);
  });
});

describe("sessionHistory helpers", () => {
  it("reuses tool display, activity tone, and latency formatting", () => {
    expect(messageKind(makeMsg({ internal_kind: "skill_restore" }))).toBe("internal");
    expect(
      messageKind(
        makeMsg({ message_type: "assistant_response", metadata: { subagent_wait: true } }),
      ),
    ).toBe("wait");
    expect(
      resolvedToolName(
        makeMsg({
          message_type: "tool_result",
          tool_name: "tool_call",
          metadata: { data: { deferred_tool: "mcp__chem__dock" } },
        }),
      ),
    ).toBe("chem:dock");
    expect(
      resolvedToolName(
        makeMsg({
          message_type: "tool_call",
          tool_name: "tool_call",
          tool_params: '{"name":"web_search"}',
        }),
      ),
    ).toBe("web_search");
    expect(activityTone("failed")).toBe("err");
    expect(activityTone("cancelled")).toBe("err");
    expect(activityTone("timed_out")).toBe("err");
    expect(activityTone("error")).toBe("err");
    expect(activityTone("completed")).toBe("ok");
    expect(activityTone("pending")).toBe("run");
    expect(activityTone("needs_answer")).toBe("warn");
    expect(activityLabel("timed_out")).not.toBe(activityLabel("idle"));
    expect(formatLatencyMs(9960)).toBe("10s");
    expect(
      formatRunMeta(makeRun({ state: "cancelled", outcome_reason: "cancelled" }), {
        includeReason: true,
      }),
    ).not.toContain("cancelled");
    expect(
      formatRunMeta(makeRun({ state: "failed", outcome_reason: "upstream_500" }), {
        includeReason: true,
      }),
    ).toContain("upstream_500");
    expect(
      rowLabel(makeMsg({ message_type: "assistant_response", has_tool_calls: true })),
    ).not.toBe(rowLabel(makeMsg({ message_type: "assistant_response", has_tool_calls: false })));
  });

  it("extracts subagent links with canonical status and empty agent_id fallback", () => {
    const links = subagentLinks(
      makeMsg({
        message_type: "user_input",
        internal_kind: "subagent_result",
        metadata: {
          subagent_result: true,
          subagent_runs: [
            { run_id: "r1", agent_id: "worker", status: "done" },
            { run_id: "r2", agent_id: "" },
          ],
        },
      }),
    );
    expect(links).toEqual([
      { run_id: "r1", agent_id: "worker", session_id: "web_sub_r1", status: "succeeded" },
      { run_id: "r2", agent_id: "r2", session_id: "web_sub_r2" },
    ]);
  });

  it("matches rounds to runs via user_message_id, legacy last_message_index, and active tail", () => {
    const r1 = makeRun({ run_id: "r1", user_message_id: "u1", last_message_index: 1 });
    const r2 = makeRun({ run_id: "r2", user_message_id: null, last_message_index: 3 });
    const r3 = makeRun({
      run_id: "r3",
      user_message_id: null,
      state: "running",
      ended_at: null,
      duration_ms: null,
      last_message_index: 0,
    });
    const assigned = new Set<string>();
    const byMsg = new Map<string, AdminRunRow>([["u1", r1]]);
    expect(
      matchRunForRound({
        turnStartId: "u1",
        startIndex: 0,
        endIndex: 1,
        startTimeMs: Date.parse("2026-12-01T00:00:00+00:00"),
        isLastRound: false,
        runs: [r1, r2, r3],
        assignedRunIds: assigned,
        runByUserMsg: byMsg,
      })?.run_id,
    ).toBe("r1");
    expect(
      matchRunForRound({
        turnStartId: "u2",
        startIndex: 2,
        endIndex: 3,
        startTimeMs: Date.parse("2026-12-01T00:01:00+00:00"),
        isLastRound: false,
        runs: [r1, r2, r3],
        assignedRunIds: assigned,
        runByUserMsg: byMsg,
      })?.run_id,
    ).toBe("r2");
    expect(
      matchRunForRound({
        turnStartId: "u3",
        startIndex: 4,
        endIndex: 4,
        startTimeMs: Date.parse("2026-12-01T00:02:00+00:00"),
        isLastRound: true,
        runs: [r1, r2, r3],
        assignedRunIds: assigned,
        runByUserMsg: byMsg,
      })?.run_id,
    ).toBe("r3");
  });

  it("groups turns, skips internal rows, collapses superseded history, and separates final replies", () => {
    const sub1 = makeRun({ run_id: "sr1", kind: "subagent", agent_id: "worker-a", session_id: "web_sub_sr1" });
    const subOrphan = makeRun({ run_id: "sr2", kind: "subagent", agent_id: "worker-b", session_id: "web_sub_sr2" });
    const { turns, unlinkedSubagents } = buildSessionThread({
      messages: [
        makeMsg({ id: "u0", message_index: 0, is_superseded: true, content: "old draft" }),
        makeMsg({ id: "u1", message_index: 1, content: "analyze TIMP1" }),
        makeMsg({ id: "mem", message_index: 2, internal_kind: "personal_memory", content: "secret" }),
        makeMsg({ id: "a1", message_index: 3, message_type: "assistant_response", has_tool_calls: true, content: "running" }),
        makeMsg({
          id: "t1",
          message_index: 4,
          message_type: "tool_result",
          tool_name: "delegate",
          metadata: { data: { run_id: "sr1", agent_id: "worker-a" } },
        }),
        makeMsg({ id: "w1", message_index: 5, message_type: "assistant_response", metadata: { subagent_wait: true }, content: "waiting" }),
        makeMsg({ id: "cb", message_index: 6, internal_kind: "subagent_result", content: "internal callback" }),
        makeMsg({ id: "f1", message_index: 7, message_type: "assistant_response", content: "final answer" }),
        makeMsg({ id: "u2", message_index: 8, content: "still running" }),
        makeMsg({ id: "a2", message_index: 9, message_type: "assistant_response", has_tool_calls: true, content: "calling" }),
      ],
      runs: [makeRun({ run_id: "r1", user_message_id: "u1" })],
      subagentRuns: [sub1, subOrphan],
    });
    expect(turns).toHaveLength(2);
    expect(turns[0]!.superseded.map((s) => s.msg.id)).toEqual(["u0"]);
    expect(turns[0]!.userMsg?.id).toBe("u1");
    expect(turns[0]!.steps.map((s) => s.msg.id)).toEqual(["a1", "t1", "w1"]);
    expect(turns[0]!.finalReply?.id).toBe("f1");
    expect(turns[0]!.subagentCount).toBe(1);
    expect(turns[1]!.finalReply).toBeNull();
    expect(turns[1]!.steps.map((s) => s.msg.id)).toEqual(["a2"]);
    expect(unlinkedSubagents.map((r) => r.run_id)).toEqual(["sr2"]);
  });
});
