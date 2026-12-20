import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import SubagentDetailDialog from "@/panels/chat/SubagentDetailDialog.vue";
import type { SubagentCard } from "@/panels/chat/chatTurnHelpers";
import type { DisplayMessage } from "@/types/message";

const fetchPageMock = vi.fn();
const fetchSingleMock = vi.fn();

vi.mock("@/lib/sessionMessages", () => ({
  fetchSessionMessagesPage: (...args: unknown[]) => fetchPageMock(...args),
  fetchSessionMessage: (...args: unknown[]) => fetchSingleMock(...args),
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function msg(
  partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">,
): DisplayMessage {
  return {
    session_id: "web_sub_run_1",
    display_content: "",
    created_at: "2026-12-13T16:40:00Z",
    ...partial,
  } as DisplayMessage;
}

function makeCard(overrides: Partial<SubagentCard> = {}): SubagentCard {
  return {
    runId: "run_2",
    agentId: "genomics-expert",
    agentName: "基因组学专家",
    sessionId: "web_sub_run_1",
    status: "running",
    content: "",
    progress: "",
    anchorIndex: 0,
    ...overrides,
  };
}

async function flush() {
  await Promise.resolve();
  await nextTick();
  await Promise.resolve();
  await nextTick();
}

async function mountDialog(opts: {
  card: SubagentCard;
  liveSteps?: DisplayMessage[];
  querying?: boolean;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  app = createApp({
    render: () =>
      h(SubagentDetailDialog, {
        open: true,
        card: opts.card,
        title: opts.card.agentName || "基因组学专家",
        liveSteps: opts.liveSteps ?? [],
        // Parent turn is typically idle (querying=false) while async background subagents run.
        querying: opts.querying ?? false,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await flush();
  return document.body;
}

beforeEach(() => {
  localStorage.clear();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  fetchPageMock.mockReset();
  fetchSingleMock.mockReset();
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  localStorage.clear();
  __resetLocaleForTests();
});

describe("SubagentDetailDialog multi-turn resume & in-flight tool rendering", () => {
  it("hides superseded Turn 1 interruption from footer and renders Turn 2 in-flight tool_call while running (even when parent querying=false)", async () => {
    const firstUser = msg({
      id: "u0",
      message_type: "user_input",
      display_content: "比较三个靶点的表达谱",
      created_at: "2026-12-13T16:30:32Z",
    });
    fetchPageMock.mockResolvedValueOnce({
      first_user: firstUser,
      has_more: false,
      oldest_index: 0,
      items: [
        firstUser,
        msg({
          id: "t1",
          message_type: "tool_result",
          tool_name: "bash",
          tool_call_id: "c1",
          display_content: "GTEx v8 查询",
          display_style: "tool_result",
        }),
        msg({
          id: "err_t1",
          message_type: "system",
          display_style: "error",
          is_error: true,
          display_content: "This turn was interrupted before completing.",
          data: { error_code: "run_interrupted", run_id: "run_1" },
          created_at: "2026-12-13T16:39:34Z",
        }),
        msg({
          id: "u2",
          message_type: "user_input",
          display_content: "继续你此前被中断的任务",
          created_at: "2026-12-13T16:43:24Z",
        }),
        msg({
          id: "t2",
          message_type: "tool_result",
          tool_name: "bash",
          tool_call_id: "c2",
          display_content: "探查 JSON 输出结构",
          display_style: "tool_result",
        }),
        msg({
          id: "pending_tc_c3",
          message_type: "tool_call",
          tool_name: "bash",
          tool_call_id: "c3",
          display_content: "HCC GEO 队列肿瘤 vs 癌旁差异表达",
          display_style: "tool_call",
          data: { summary: "HCC GEO 队列肿瘤 vs 癌旁差异表达" },
          created_at: "2026-12-13T16:52:04Z",
        }),
      ],
    });

    const body = await mountDialog({ card: makeCard({ status: "running" }), querying: false });

    // No red terminal error pinned to the answer footer while resumed run is active.
    expect(body.querySelector(".subagent-detail-answer .err-text")).toBeNull();
    // No misleading "暂无返回内容" placeholder while running.
    expect(body.querySelector(".subagent-detail-answer .subagent-detail-empty")).toBeNull();

    // Process fold auto-opened for running subagent and shows historical interruption in-place (muted).
    const processBody = body.querySelector(".process-body");
    expect(processBody).not.toBeNull();
    const histErr = processBody?.querySelector(".trace-ln--hist-err");
    expect(histErr?.textContent).toContain("此前在此处中断，后续已续跑");

    // In-flight tool_call is visible with running indicator even though parent querying=false.
    const processText = processBody?.textContent || "";
    expect(processText).toContain("HCC GEO 队列肿瘤 vs 癌旁差异表达");
    expect(processBody?.querySelector(".trace-run")).not.toBeNull();
  });

  it("shows Turn 2 final answer cleanly without pinning Turn 1 interruption after resume succeeds", async () => {
    const firstUser = msg({
      id: "u0",
      message_type: "user_input",
      display_content: "Initial task",
    });
    fetchPageMock.mockResolvedValueOnce({
      first_user: firstUser,
      has_more: false,
      oldest_index: 0,
      items: [
        firstUser,
        msg({
          id: "err_t1",
          message_type: "system",
          display_style: "error",
          is_error: true,
          display_content: "This turn was interrupted before completing.",
          data: { error_code: "run_interrupted", run_id: "run_1" },
        }),
        msg({
          id: "u2",
          message_type: "user_input",
          display_content: "Continue",
        }),
        msg({
          id: "ans_t2",
          message_type: "assistant_response",
          display_content: "## 最终表达谱结论\nCLDN18.2 在肝癌中阳性率极低。",
        }),
      ],
    });

    const body = await mountDialog({ card: makeCard({ status: "succeeded" }) });

    expect(body.querySelector(".subagent-detail-answer .err-text")).toBeNull();
    expect(body.querySelector(".subagent-detail-answer")?.textContent).toContain("最终表达谱结论");
  });

  it("shows subagent-scoped interruption message in footer when Turn 1 is interrupted and NOT resumed", async () => {
    const firstUser = msg({
      id: "u0",
      message_type: "user_input",
      display_content: "Initial task",
    });
    fetchPageMock.mockResolvedValueOnce({
      first_user: firstUser,
      has_more: false,
      oldest_index: 0,
      items: [
        firstUser,
        msg({
          id: "t1",
          message_type: "tool_result",
          tool_name: "bash",
          tool_call_id: "c1",
          display_content: "step 1",
          display_style: "tool_result",
        }),
        msg({
          id: "err_t1",
          message_type: "system",
          display_style: "error",
          is_error: true,
          display_content: "This turn was interrupted before completing.",
          data: { error_code: "run_interrupted", run_id: "run_1" },
        }),
      ],
    });

    const body = await mountDialog({ card: makeCard({ runId: "run_1", status: "cancelled" }) });

    const footerErr = body.querySelector(".subagent-detail-answer .err-text");
    expect(footerErr).not.toBeNull();
    expect(footerErr?.textContent).toContain("主对话中回复「继续」");
    expect(body.querySelector(".process-body .trace-ln--hist-err")).toBeNull();
  });

  it("does not leak Turn 1 answer into footer while Turn 2 is resumed and running", async () => {
    const firstUser = msg({
      id: "u0",
      message_type: "user_input",
      display_content: "Round 1",
    });
    fetchPageMock.mockResolvedValueOnce({
      first_user: firstUser,
      has_more: false,
      oldest_index: 0,
      items: [
        firstUser,
        msg({
          id: "ans_t1",
          message_type: "assistant_response",
          display_content: "## Round 1 old report\n" + "detail ".repeat(40),
        }),
        msg({
          id: "u2",
          message_type: "user_input",
          display_content: "Round 2 follow-up",
        }),
        msg({
          id: "pending_tc_c9",
          message_type: "tool_call",
          tool_name: "python",
          tool_call_id: "c9",
          display_content: "Re-running analysis",
          display_style: "tool_call",
          data: { summary: "Re-running analysis" },
        }),
      ],
    });

    const body = await mountDialog({
      card: makeCard({ status: "running", content: "Old fallback text" }),
    });

    expect(body.querySelector(".subagent-detail-answer")?.textContent?.trim() || "").toBe("");
    expect(body.querySelector(".process-body")?.textContent).toContain("Re-running analysis");
  });

  it("deduplicates REST pending_tc and live SSE tool_call rows for the same tool_call_id", async () => {
    const firstUser = msg({
      id: "u0",
      message_type: "user_input",
      display_content: "Run long script",
    });
    fetchPageMock.mockResolvedValueOnce({
      first_user: firstUser,
      has_more: false,
      oldest_index: 0,
      items: [
        firstUser,
        msg({
          id: "pending_tc_c7",
          message_type: "tool_call",
          tool_name: "bash",
          tool_call_id: "c7",
          display_content: "下载 GSE14520 矩阵",
          display_style: "tool_call",
          data: { summary: "下载 GSE14520 矩阵" },
        }),
      ],
    });

    const body = await mountDialog({
      card: makeCard({ status: "running" }),
      liveSteps: [
        msg({
          id: "live-uuid-c7",
          message_type: "tool_call",
          tool_name: "bash",
          tool_call_id: "c7",
          display_content: "下载 GSE14520 矩阵",
          display_style: "tool_call",
          data: { summary: "下载 GSE14520 矩阵" },
        }),
      ],
    });

    const runningBadges = body.querySelectorAll(".process-body .trace-run");
    expect(runningBadges.length).toBe(1);
    const traceLines = body.querySelectorAll(".process-body .trace-ln");
    expect(traceLines.length).toBe(1);
  });
});
