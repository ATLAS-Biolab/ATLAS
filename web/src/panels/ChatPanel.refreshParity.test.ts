import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { SLASH_COMMANDS_ENABLED } from "@/lib/composerSlash";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function msg(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "s1", display_content: "", ...partial } as DisplayMessage;
}

beforeEach(() => {
  localStorage.clear();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(async () => new Response(JSON.stringify({ activity: "idle" }))),
  );
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
  localStorage.clear();
  __resetLocaleForTests();
});

async function mountPanel(opts: {
  messages: DisplayMessage[];
  querying?: boolean;
  historyLoading?: boolean;
  historyHasMore?: boolean;
  historyLoadingOlder?: boolean;
  onHydrateDetails?: (m: DisplayMessage) => void;
  onLoadOlder?: () => void;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth1", "admin", null, "admin", "admin");

  const messages = ref<DisplayMessage[]>(opts.messages);
  const querying = ref(opts.querying ?? false);
  const historyLoading = ref(opts.historyLoading ?? false);
  const historyHasMore = ref(opts.historyHasMore ?? false);
  const historyLoadingOlder = ref(opts.historyLoadingOlder ?? false);
  const modelValue = ref("");

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: modelValue.value,
        "onUpdate:modelValue": (v: string) => {
          modelValue.value = v;
        },
        messages: messages.value,
        pendingPermission: null,
        sessionId: "s1",
        historyLoading: historyLoading.value,
        historyHasMore: historyHasMore.value,
        historyLoadingOlder: historyLoadingOlder.value,
        querying: querying.value,
        readonly: false,
        composerEnabled: true,
        onHydrateDetails: opts.onHydrateDetails,
        onLoadOlder: opts.onLoadOlder,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return { root, messages, querying, historyLoading, historyHasMore, historyLoadingOlder };
}

describe("ChatPanel refresh & SSOT parity", () => {
  it("never locks the composer stop button when querying is false even if a legacy message says running", async () => {
    const { root: el } = await mountPanel({
      querying: false,
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "Run experts" }),
        msg({
          id: "d1",
          message_type: "tool_result",
          tool_name: "delegate",
          display_content: "launched worker",
          data: {
            status: "running",
            run_id: "run_legacy_stuck",
            agent_id: "worker",
            subagent_runs: [{ run_id: "run_legacy_stuck", agent_id: "worker", status: "running" }],
          },
        }),
      ],
    });

    const sendBtn = el.querySelector<HTMLButtonElement>(".action-btn");
    expect(sendBtn).not.toBeNull();
    expect(sendBtn?.classList.contains("action-btn--busy")).toBe(false);
  });

  it("keeps tool traces expandable with chevrons after refresh when details_omitted is true", async () => {
    const hydrated: DisplayMessage[] = [];
    const { root: el } = await mountPanel({
      querying: true,
      onHydrateDetails: (m) => hydrated.push(m),
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "Check skills" }),
        msg({
          id: "s1",
          message_type: "tool_result",
          tool_name: "skill_get",
          display_content: "skill: html-report-generation",
          data: {
            summary: "skill: html-report-generation",
            details_omitted: true,
          },
        }),
      ],
    });

    const traceBtn = el.querySelector<HTMLButtonElement>(".trace-sum");
    expect(traceBtn).not.toBeNull();
    expect(traceBtn?.classList.contains("is-static")).toBe(false);
    expect(traceBtn?.querySelector(".trace-chev")).not.toBeNull();

    traceBtn!.click();
    await nextTick();
    expect(hydrated).toHaveLength(1);
    expect(hydrated[0]?.id).toBe("s1");
  });

  it("renders server-projected mid-run subagent fold/live cards with display names and live progress", async () => {
    const { root: el } = await mountPanel({
      querying: true,
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "MASH analysis" }),
        msg({
          id: "d1",
          message_type: "tool_result",
          tool_name: "delegate",
          tool_call_id: "tc1",
          display_content: "launched clinical",
          data: {
            status: "succeeded",
            run_id: "run_done_1",
            agent_id: "clinical-expert",
            subagent_runs: [
              {
                run_id: "run_done_1",
                agent_id: "clinical-expert",
                agent_name: "临床与文献情报专家",
                status: "succeeded",
              },
            ],
          },
        }),
        msg({
          id: "d2",
          message_type: "tool_result",
          tool_name: "delegate",
          tool_call_id: "tc2",
          display_content: "launched medchem",
          data: {
            status: "running",
            run_id: "run_live_2",
            agent_id: "medchem-expert",
            subagent_runs: [
              {
                run_id: "run_live_2",
                agent_id: "medchem-expert",
                agent_name: "药物化学信息专家",
                status: "running",
                progress_message: {
                  id: "sub_m1",
                  session_id: "web_sub_run_live_2",
                  message_type: "tool_result",
                  tool_name: "url_fetch",
                  display_content: "fetched",
                },
              },
            ],
          },
        }),
      ],
    });

    const cards = [...el.querySelectorAll<HTMLElement>(".subagent-card")];
    expect(cards).toHaveLength(2);
    expect(cards[0]?.classList.contains("subagent-card--fold")).toBe(true);
    expect(cards[0]?.textContent).toContain("临床与文献情报专家");
    expect(cards[0]?.textContent).toContain("已完成");

    expect(cards[1]?.classList.contains("subagent-card--live")).toBe(true);
    expect(cards[1]?.textContent).toContain("药物化学信息专家");
    expect(cards[1]?.textContent).toContain("运行中");
    expect(cards[1]?.querySelector(".subagent-card-meta")?.textContent?.trim()).toBeTruthy();
  });

  it("pins to bottom pre-paint on initial F5 historyLoading completion", async () => {
    const { root: el, messages, historyLoading } = await mountPanel({
      historyLoading: true,
      messages: [],
    });
    const scroller = el.querySelector<HTMLElement>(".chat-scroll")!;
    let scrollHeight = 200;
    let scrollTop = 0;
    Object.defineProperty(scroller, "clientHeight", { get: () => 500, configurable: true });
    Object.defineProperty(scroller, "scrollHeight", { get: () => scrollHeight, configurable: true });
    Object.defineProperty(scroller, "scrollTop", {
      get: () => scrollTop,
      set: (v: number) => {
        scrollTop = v;
      },
      configurable: true,
    });

    scrollHeight = 3200;
    messages.value = [
      msg({ id: "u1", message_type: "user_input", display_content: "Hi" }),
      msg({ id: "a1", message_type: "assistant_response", display_content: "Hello" }),
    ];
    historyLoading.value = false;
    // A single nextTick commits DOM + post-flush watcher before browser paint.
    await nextTick();
    expect(scrollTop).toBe(3200);
  });

  it("prefetches older history smoothly within 360px of top and preserves scroll on merged turn", async () => {
    let loadOlderCount = 0;
    const { root: el, messages, historyLoadingOlder } = await mountPanel({
      historyHasMore: true,
      onLoadOlder: () => {
        loadOlderCount += 1;
      },
      messages: [
        // First visible row is a split agent turn (agent-a2) that will merge when a1 prepends.
        msg({ id: "a2", message_type: "assistant_response", display_content: "Second half" }),
      ],
    });
    const scroller = el.querySelector<HTMLElement>(".chat-scroll")!;
    let scrollTop = 1000;
    Object.defineProperty(scroller, "clientHeight", { get: () => 500, configurable: true });
    // Reflect real browser layout: scrollHeight grows as soon as Vue patches the merged turn (agent-a2 -> agent-a1).
    Object.defineProperty(scroller, "scrollHeight", {
      get: () => (scroller.querySelector('[data-turn-id="agent-a1"]') ? 1900 : 1000),
      configurable: true,
    });
    Object.defineProperty(scroller, "scrollTop", {
      get: () => scrollTop,
      set: (v: number) => {
        scrollTop = v;
      },
      configurable: true,
    });

    // Wait for initial mount bottom-pin lock to clear, then simulate user scrolling near top (<= 360px).
    await new Promise((r) => setTimeout(r, 180));
    scroller.dispatchEvent(new WheelEvent("wheel", { deltaY: -120 }));
    scrollTop = 280;
    scroller.dispatchEvent(new Event("scroll"));
    expect(loadOlderCount).toBe(1);

    // Simulate HTTP fetch in flight while user scrolls further up to scrollTop = 140.
    historyLoadingOlder.value = true;
    await nextTick();
    scrollTop = 140;

    // Prepend an older agent step into the SAME turn (turnId changes agent-a2 -> agent-a1)
    // in the same tick as historyLoadingOlder -> false.
    messages.value = [
      msg({ id: "a1", message_type: "tool_result", tool_name: "bash", display_content: "step 1" }),
      ...messages.value,
    ];
    historyLoadingOlder.value = false;
    await nextTick();
    // Pre-flush captured scrollTop=140 & scrollHeight=1000; post-flush saw scrollHeight=1900
    // right after DOM patch and anchored scrollTop = 140 + (1900 - 1000) = 1040 before paint!
    expect(scrollTop).toBe(1040);
  });

  it("deduplicates hydrate-details emissions by underlying message id when expanding process fold", async () => {
    const hydrated: DisplayMessage[] = [];
    const { root: el } = await mountPanel({
      querying: false,
      onHydrateDetails: (m) => hydrated.push(m),
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "Analyze TIMP1" }),
        msg({
          id: "msg_mid_1",
          message_type: "assistant_response",
          display_content: "已启动调研，等待结果汇总。",
          data: { reasoning_omitted: true },
        }),
        msg({
          id: "msg_tool_1",
          message_type: "tool_result",
          tool_name: "read_file",
          display_content: "ok",
        }),
        msg({
          id: "msg_mid_2",
          message_type: "assistant_response",
          display_content: "临床情报已回收。",
          data: { reasoning_omitted: true },
        }),
        msg({
          id: "msg_final",
          message_type: "assistant_response",
          display_content: "最终结论",
          data: { reasoning_omitted: true },
        }),
      ],
    });

    const toggleBtn = el.querySelector<HTMLButtonElement>(".process-sum");
    expect(toggleBtn).not.toBeNull();
    toggleBtn!.click();
    await nextTick();

    const targetIds = hydrated.map((m) => String(m.data?.source_message_id || m.id));
    expect(targetIds).toEqual(["msg_mid_1", "msg_mid_2", "msg_final"]);
    expect(new Set(targetIds).size).toBe(targetIds.length);
  });

  it("avoids menu layout reads and redundant autoResize bounce-backs on plain typing", async () => {
    const { root: el } = await mountPanel({
      querying: false,
      messages: [
        msg({ id: "u1", message_type: "user_input", display_content: "Hi" }),
        msg({ id: "a1", message_type: "assistant_response", display_content: "Hello" }),
      ],
    });
    const composerBox = el.querySelector<HTMLElement>(".composer-box")!;
    const editor = el.querySelector<HTMLElement>(".composer-textarea")!;
    expect(composerBox).not.toBeNull();
    expect(editor).not.toBeNull();

    await nextTick();
    let rectCalls = 0;
    const origRect = composerBox.getBoundingClientRect.bind(composerBox);
    vi.spyOn(composerBox, "getBoundingClientRect").mockImplementation(() => {
      rectCalls += 1;
      return origRect();
    });
    let scrollHeightReads = 0;
    Object.defineProperty(editor, "scrollHeight", {
      get: () => {
        scrollHeightReads += 1;
        return 48;
      },
      configurable: true,
    });

    // Type 15 plain characters (neither @ nor / menu open).
    let text = "";
    for (let i = 0; i < 15; i += 1) {
      text += "a";
      editor.textContent = text;
      editor.dispatchEvent(new Event("input", { bubbles: true }));
      await nextTick();
      await nextTick();
    }
    // Window scroll while menu is closed must also NOT trigger getBoundingClientRect().
    window.dispatchEvent(new Event("scroll"));
    await nextTick();

    expect(rectCalls).toBe(0);
    // Exactly 1 autoResize() per keystroke (not 3x via watch(inputModel) + watch(props.modelValue)).
    expect(scrollHeightReads).toBe(15);

    // Typing the active menu trigger opens the popup menu and measures position once.
    const trigger = SLASH_COMMANDS_ENABLED ? "/" : "@";
    editor.textContent = trigger;
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    editor.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    await nextTick();
    expect(rectCalls).toBeGreaterThan(0);
  });
});
