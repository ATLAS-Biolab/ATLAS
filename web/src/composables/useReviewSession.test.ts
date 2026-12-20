import { createPinia, setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import {
  formatReviewForward,
  mergeReviewHistory,
  useReviewSession,
} from "@/composables/useReviewSession";
import type { StreamEvent, StreamEventType } from "@/types/stream";
import type { DisplayMessage } from "@/types/message";

let seqCounter = 1;

function streamEvent(
  type: StreamEventType,
  payload: Record<string, unknown>,
  sessionId = "web_review_1",
): StreamEvent {
  const seq = seqCounter++;
  return {
    seq,
    event_id: `ev_${seq}`,
    type,
    timestamp: new Date().toISOString(),
    session_id: sessionId,
    root_session_id: sessionId,
    payload,
  };
}

describe("useReviewSession stream handling", () => {
  it("accumulates item.delta text into a canonical local assistant bubble", () => {
    const review = useReviewSession(ref("web_src"));
    review.reviewSession.value = {
      id: "web_review_1",
      title: "review",
      parent_session_id: "web_src",
    } as never;

    review.handleEvent(streamEvent("run.state", { state: "running" }));
    review.handleEvent(
      streamEvent("item.started", {
        item_id: "msg_rev_001",
        message_type: "assistant_response",
      }),
    );
    review.handleEvent(
      streamEvent("item.delta", {
        item_id: "msg_rev_001",
        channel: "text",
        delta: "先看",
        done: false,
      }),
    );
    review.handleEvent(
      streamEvent("item.delta", {
        item_id: "msg_rev_001",
        channel: "text",
        delta: "结论",
        done: false,
      }),
    );

    expect(review.querying.value).toBe(true);
    const assistants = review.messages.value.filter(
      (item) => item.message_type === "assistant_response",
    );
    expect(assistants).toHaveLength(1);
    expect(assistants[0].id).toBe("msg_rev_001");
    expect(assistants[0].display_content).toBe("先看结论");
    expect(assistants[0].data?._streaming).toBe(true);
    expect(review.inFlightStreamId.value).toBe("msg_rev_001");
  });

  it("tracks run.state phase and tool_name for live hints", () => {
    const review = useReviewSession(ref("web_src"));
    review.handleEvent(streamEvent("run.state", { state: "running" }));
    review.handleEvent(
      streamEvent("run.state", {
        state: "running",
        phase: "tools",
        iteration: 1,
        tool_name: "session_read",
      }),
    );

    expect(review.queryStatus.value).toEqual({
      phase: "tools",
      iteration: 1,
      toolName: "session_read",
    });
  });

  it("finalizes streaming bubble in place when item.completed arrives on same canonical id", () => {
    const review = useReviewSession(ref("web_src"));
    review.reviewSession.value = {
      id: "web_review_1",
      title: "review",
      parent_session_id: "web_src",
    } as never;

    review.handleEvent(streamEvent("run.state", { state: "running" }));
    review.handleEvent(
      streamEvent("item.delta", {
        item_id: "msg_final",
        channel: "text",
        delta: "草稿",
        done: false,
      }),
    );
    review.handleEvent(
      streamEvent("item.completed", {
        item: {
          id: "msg_final",
          session_id: "web_review_1",
          message_type: "assistant_response",
          display_content: "终稿",
        },
      }),
    );
    review.handleEvent(streamEvent("run.state", { state: "done" }));

    const assistants = review.messages.value.filter(
      (item) => item.message_type === "assistant_response",
    );
    expect(assistants).toHaveLength(1);
    expect(assistants[0].id).toBe("msg_final");
    expect(assistants[0].display_content).toBe("终稿");
    expect(review.querying.value).toBe(false);
    expect(review.inFlightStreamId.value).toBeNull();
  });

  it("keeps reasoning stream outside the message list", () => {
    const review = useReviewSession(ref("web_src"));
    review.handleEvent(streamEvent("run.state", { state: "running" }));
    review.handleEvent(
      streamEvent("item.delta", {
        item_id: "msg_r1",
        channel: "reasoning",
        delta: "核对引用",
        done: false,
      }),
    );

    expect(review.streamingReasoning.value).toBe("核对引用");
    expect(review.streamingReasoningItemId.value).toBe("msg_r1");
    expect(review.messages.value).toHaveLength(0);
  });

  it("keeps the form on the latest unsent batch", () => {
    const review = useReviewSession(ref("web_src"));
    review.messages.value = [
      {
        id: "msg_old",
        session_id: "web_review_1",
        message_type: "tool_result",
        tool_name: "review_suggest",
        display_content: "",
        data: {
          suggestions: [
            { id: "sug_old", text: "旧建议" },
            { id: "sug_kept", text: "未发送的旧建议" },
          ],
        },
      },
      {
        id: "msg_new",
        session_id: "web_review_1",
        message_type: "tool_result",
        tool_name: "review_suggest",
        display_content: "",
        data: {
          suggestions: [
            { id: "sug_a", text: "新建议 A" },
            { id: "sug_b", text: "新建议 B" },
          ],
        },
      },
    ];

    review.toggleSuggestion("sug_old");
    review.toggleSuggestion("sug_a");
    expect(review.selectedIds.value).toEqual(["sug_old", "sug_a"]);

    review.markSelectedSent();
    expect(review.pendingSuggestions.value.map((item) => item.id)).toEqual(["sug_b"]);
    expect(review.archiveSuggestions.value.map((item) => item.id)).toEqual([
      "sug_old",
      "sug_kept",
      "sug_a",
    ]);
    expect(review.suggestions.value.find((item) => item.id === "sug_a")?.sent).toBe(true);
    expect(review.buildForwardText()).toBe("");
  });

  it("treats suggestions already pasted into the source chat as sent", () => {
    const text =
      "补齐 DepMap 与 TCGA 两张定量表的溯源，并写明 cBioPortal profile ID，否则结论不成立。";
    const source = ref<DisplayMessage[]>([
      {
        id: "msg_forward",
        session_id: "web_src",
        message_type: "user_input",
        display_content: [
          "请根据以下审查建议继续处理：",
          "review_session_id: web_review_1",
          "",
          `1. ${text}`,
        ].join("\n"),
      },
    ]);
    const review = useReviewSession(ref("web_src"), source);
    review.messages.value = [
      {
        id: "msg_new",
        session_id: "web_review_1",
        message_type: "tool_result",
        tool_name: "review_suggest",
        display_content: "",
        data: { suggestions: [{ id: "sug_a", text }] },
      },
    ];

    expect(review.suggestions.value[0]?.sent).toBe(true);
    expect(review.pendingSuggestions.value).toEqual([]);
    review.toggleSuggestion("sug_a");
    expect(review.selectedIds.value).toEqual([]);
  });

  it("treats a plain composer send of the suggestion text as sent", () => {
    const text =
      "补齐 DepMap 与 TCGA 两张定量表的溯源，并写明 cBioPortal profile ID，否则结论不成立。";
    const source = ref<DisplayMessage[]>([
      {
        id: "msg_forward",
        session_id: "web_src",
        message_type: "user_input",
        display_content: text,
      },
    ]);
    const review = useReviewSession(ref("web_src"), source);
    review.messages.value = [
      {
        id: "msg_new",
        session_id: "web_review_1",
        message_type: "tool_result",
        tool_name: "review_suggest",
        display_content: "",
        data: { suggestions: [{ id: "sug_a", text }] },
      },
    ];

    expect(review.suggestions.value[0]?.sent).toBe(true);
  });

  it("keeps a hydrated transcript when reconnect stream.snapshot is empty or only the tail", () => {
    const review = useReviewSession(ref("web_src"));
    const older = {
      id: "msg_user",
      session_id: "web_review_1",
      message_type: "user_input",
      display_content: "审查一下正确性",
    } as DisplayMessage;
    const answer = {
      id: "msg_answer",
      session_id: "web_review_1",
      message_type: "assistant_response",
      display_content: "记录里能核对的部分如下。",
    } as DisplayMessage;
    review.messages.value = [older, answer];

    review.handleEvent(
      streamEvent("stream.snapshot", {
        snapshot_seq: 1,
        messages: [],
        has_more: false,
        total: 2,
      }),
    );
    expect(review.messages.value.map((item) => item.id)).toEqual(["msg_user", "msg_answer"]);

    review.handleEvent(
      streamEvent("stream.snapshot", {
        snapshot_seq: 2,
        messages: [answer],
        has_more: true,
        total: 2,
      }),
    );
    expect(review.messages.value.map((item) => item.id)).toEqual(["msg_user", "msg_answer"]);
    expect(review.historySynced.value).toBe(true);
  });

  it("converges stale querying/cancelling on stream.snapshot and terminal run.state", () => {
    const review = useReviewSession(ref("web_src"));
    review.handleEvent(streamEvent("run.state", { state: "running" }));
    expect(review.querying.value).toBe(true);

    review.handleEvent(
      streamEvent("stream.snapshot", {
        snapshot_seq: 3,
        messages: [],
        has_more: false,
        total: 0,
        querying: false,
      }),
    );
    expect(review.querying.value).toBe(false);
    expect(review.cancelling.value).toBe(false);

    review.handleEvent(streamEvent("run.state", { state: "running" }));
    expect(review.querying.value).toBe(true);
    review.handleEvent(streamEvent("run.state", { state: "done" }));
    expect(review.querying.value).toBe(false);
    expect(review.cancelling.value).toBe(false);
  });

  it("derives live and reloaded review errors from canonical SYSTEM(is_error) and persisted ReviewResult", async () => {
    setActivePinia(createPinia());
    __resetLocaleForTests();
    setLocalePreference("zh-CN");

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/events")) {
        // Keep SSE stream open cleanly without triggering network errors in jsdom.
        return new Response(
          new ReadableStream({
            start() {},
          }),
          { status: 200, headers: { "Content-Type": "text/event-stream" } },
        );
      }
      if (url.includes("/messages")) {
        return new Response(JSON.stringify({ items: [], has_more: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          items: [
            {
              session_id: "web_review_dead",
              anchor_message_id: "msg_anchor_reloaded",
              status: "interrupted",
              body: "",
              suggestions: [],
              error_code: "run_interrupted",
              error_message: "This turn was interrupted before completing.",
            },
            {
              session_id: "web_review_live",
              anchor_message_id: "msg_anchor_live",
              status: "running",
              body: "",
              suggestions: [],
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
      const sourceId = ref<string | null>("web_123456789abc");
      const review = useReviewSession(sourceId);
      await new Promise((resolve) => setTimeout(resolve, 25));

      const reloaded = review.viewFor("msg_anchor_reloaded");
      expect(reloaded).not.toBeNull();
      expect(reloaded?.querying).toBe(false);
      expect(reloaded?.error).toContain("意外中断");

      // Live canonical SYSTEM(is_error=true) on the resumed running review surfaces error.
      review.handleEvent(streamEvent("run.state", { state: "running" }, "web_review_live"));
      review.handleEvent(
        streamEvent(
          "item.completed",
          {
            item: {
              id: "msg_err_1",
              session_id: "web_review_live",
              message_type: "system",
              display_style: "error",
              display_content: "Context exceeded model token budget.",
              is_error: true,
              data: { error_code: "context_over_budget" },
            },
          },
          "web_review_live",
        ),
      );
      review.handleEvent(streamEvent("run.state", { state: "failed" }, "web_review_live"));

      const liveView = review.viewFor("msg_anchor_live");
      expect(liveView).not.toBeNull();
      expect(liveView?.querying).toBe(false);
      expect(liveView?.error).toContain("上下文");
      review.closeReview();
    } finally {
      vi.unstubAllGlobals();
      __resetLocaleForTests();
    }
  });
});

describe("mergeReviewHistory", () => {
  it("replaces with a complete server page and keeps local rows when the snapshot is a tail", () => {
    const local = [{ id: "a" }, { id: "b" }] as DisplayMessage[];
    const tail = [{ id: "b" }] as DisplayMessage[];
    const full = [{ id: "a" }, { id: "b" }, { id: "c" }] as DisplayMessage[];

    expect(mergeReviewHistory(local, [], false)).toBe(local);
    expect(mergeReviewHistory(local, tail, true).map((item) => item.id)).toEqual(["a", "b"]);
    expect(mergeReviewHistory(local, full, false).map((item) => item.id)).toEqual(["a", "b", "c"]);
    expect(mergeReviewHistory([], tail, true).map((item) => item.id)).toEqual(["b"]);
  });
});

describe("formatReviewForward", () => {
  it("numbers the picked suggestions and ends with the narrow-fix rule", () => {
    const lines = formatReviewForward(["  剂量单位错误  ", "", "暴露量无来源"]).split("\n");
    expect(lines[0]).toBe("请根据以下审查建议修改：");
    expect(lines[1]).toBe("1. 剂量单位错误");
    expect(lines[2]).toBe("2. 暴露量无来源");
    expect(lines[3]).toContain("不写行号和条数统计");
    expect(lines).toHaveLength(4);
    expect(formatReviewForward([])).toBe("");
  });
});
