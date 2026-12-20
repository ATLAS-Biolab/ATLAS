import { createPinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChatPanel from "@/panels/ChatPanel.vue";
import type { DisplayMessage, PermissionRequestPayload } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

function message(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
  return { session_id: "assistant:s1", display_content: "", ...partial } as DisplayMessage;
}

async function mountHideProcessChat(runtimeProps: () => {
  messages: DisplayMessage[];
  querying?: boolean;
  hideProcess?: boolean;
  streamingReasoning?: string;
  streamingReasoningDone?: boolean;
  inFlightStreamId?: string | null;
  queryStatus?: { phase: string; iteration: number; toolName: string } | null;
  pendingPermission?: PermissionRequestPayload | null;
}): Promise<HTMLElement> {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ activity: "idle" }))));
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(ChatPanel, {
        hideHead: true,
        hideProcess: true,
        modelValue: "",
        pendingPermission: null,
        streamingReasoning: "",
        streamingReasoningDone: false,
        inFlightStreamId: null,
        queryStatus: null,
        ...runtimeProps(),
      }),
  });
  app.use(createPinia());
  app.mount(root);
  await nextTick();
  return root;
}

describe("ChatPanel hideProcess (Personal Assistant bubble mode)", () => {
  it("hides thinking/tool traces and process fold, while surfacing every LLM output as separate bubbles", async () => {
    const el = await mountHideProcessChat(() => ({
      querying: false,
      messages: [
        message({ id: "u1", message_type: "user_input", display_content: "帮我看看项目进展" }),
        message({
          id: "th1",
          message_type: "assistant_response",
          display_style: "thinking",
          display_content: "先调用项目列表工具查看状态",
        }),
        message({
          id: "a1",
          message_type: "assistant_response",
          display_content: "我先帮你查一下最近的项目进展。",
          data: { thinking: "内部思考内容不应展示" },
        }),
        message({
          id: "t1",
          message_type: "tool_result",
          tool_name: "project_list",
          display_content: '{"projects":[]}',
        }),
        message({
          id: "a2",
          message_type: "assistant_response",
          display_content: "查到了，目前有两个进行中的项目。",
        }),
      ],
    }));

    expect(el.querySelector(".process-fold")).toBeNull();
    expect(el.querySelector(".trace")).toBeNull();
    expect(el.textContent).not.toContain("先调用项目列表工具查看状态");
    expect(el.textContent).not.toContain("内部思考内容不应展示");
    expect(el.textContent).not.toContain("project_list");

    const bubbles = Array.from(el.querySelectorAll(".agent-final .atext")).map((node) =>
      node.textContent?.trim(),
    );
    expect(bubbles).toEqual([
      "我先帮你查一下最近的项目进展。",
      "查到了，目前有两个进行中的项目。",
    ]);
  });

  it("shows bubbled rolling loading indicator before first token, during hidden thinking, and between multi-bubbles while tools run", async () => {
    const messages = ref<DisplayMessage[]>([
      message({ id: "u1", message_type: "user_input", display_content: "帮我查资料" }),
    ]);
    const querying = ref(true);
    const streamingReasoning = ref("正在分析用户意图...");
    const inFlightStreamId = ref<string | null>(null);
    const queryStatus = ref<{ phase: string; iteration: number; toolName: string } | null>(null);
    const pendingPermission = ref<PermissionRequestPayload | null>(null);

    const el = await mountHideProcessChat(() => ({
      messages: messages.value,
      querying: querying.value,
      streamingReasoning: streamingReasoning.value,
      inFlightStreamId: inFlightStreamId.value,
      queryStatus: queryStatus.value,
      pendingPermission: pendingPermission.value,
    }));

    // 1. Before any visible text arrives (even while reasoning is streaming): show bubbled "正在思考中", never thinking trace.
    expect(el.querySelector(".trace")).toBeNull();
    expect(el.textContent).not.toContain("正在分析用户意图");
    expect(el.querySelector(".thinking-hint.thinking-hint--bubble")?.textContent?.trim()).toBe("正在思考中");
    expect(el.querySelector(".thinking-hint--bubble .thinking-dots")).not.toBeNull();

    // 2. While Bubble 1 is actively streaming visible text: hide the loading bubble.
    messages.value = [
      ...messages.value,
      message({ id: "a1", message_type: "assistant_response", display_content: "我先查一下" }),
    ];
    inFlightStreamId.value = "a1";
    await nextTick();
    expect(el.querySelector(".thinking-hint")).toBeNull();
    expect(el.textContent).toContain("我先查一下");

    // 3. Bubble 1 finishes and a tool runs: same loading bubble shows the tool action only (no trace/params).
    inFlightStreamId.value = null;
    queryStatus.value = { phase: "tools", iteration: 1, toolName: "web_search" };
    messages.value = [
      ...messages.value,
      message({
        id: "tc1",
        message_type: "tool_call",
        tool_name: "web_search",
        tool_call_id: "call_1",
      }),
    ];
    await nextTick();
    expect(el.querySelector(".trace")).toBeNull();
    expect(el.textContent).not.toContain("web_search");
    expect(el.querySelector(".thinking-hint.thinking-hint--bubble")?.textContent?.trim()).toBe("正在搜索网页");
    expect(el.querySelector(".thinking-hint--bubble .thinking-dots")).not.toBeNull();

    // 3b. Personal assistant tool shows friendly action too.
    queryStatus.value = { phase: "tools", iteration: 2, toolName: "project_list" };
    messages.value = [
      ...messages.value,
      message({
        id: "tr0",
        message_type: "tool_result",
        tool_name: "web_search",
        tool_call_id: "call_1",
        display_content: "ok",
      }),
      message({
        id: "tc2",
        message_type: "tool_call",
        tool_name: "project_list",
        tool_call_id: "call_2",
      }),
    ];
    await nextTick();
    expect(el.querySelector(".thinking-hint.thinking-hint--bubble")?.textContent?.trim()).toBe("正在查看项目");

    // 3c. Once tool completes and LLM thinks again, reverts to "正在思考中".
    queryStatus.value = { phase: "llm", iteration: 3, toolName: "" };
    messages.value = [
      ...messages.value,
      message({
        id: "tr2",
        message_type: "tool_result",
        tool_name: "project_list",
        tool_call_id: "call_2",
        display_content: "[]",
      }),
    ];
    await nextTick();
    expect(el.querySelector(".thinking-hint.thinking-hint--bubble")?.textContent?.trim()).toBe("正在思考中");

    // 4. Waiting on a permission card: pause/hide the loading bubble.
    pendingPermission.value = {
      request_id: "perm_1",
      tool_name: "project_create",
      operation: "create_project",
      parameters: { name: "Demo" },
      timeout_seconds: 120,
    };
    await nextTick();
    expect(el.querySelector(".thinking-hint")).toBeNull();

    // 5. Permission resolved, Bubble 2 arrives, query finishes: both bubbles remain, no fold, no loading bubble.
    pendingPermission.value = null;
    messages.value = [
      ...messages.value,
      message({
        id: "tr1",
        message_type: "tool_result",
        tool_name: "web_search",
        tool_call_id: "call_1",
        display_content: "ok",
      }),
      message({ id: "a2", message_type: "assistant_response", display_content: "查完了，这是结论。" }),
    ];
    queryStatus.value = null;
    querying.value = false;
    await nextTick();
    expect(el.querySelector(".thinking-hint")).toBeNull();
    expect(el.querySelector(".process-fold")).toBeNull();
    const finalBubbles = Array.from(el.querySelectorAll(".agent-final .atext")).map((node) =>
      node.textContent?.trim(),
    );
    expect(finalBubbles).toEqual(["我先查一下", "查完了，这是结论。"]);
  });

  it("still surfaces explicit error messages in completed turns when hideProcess is enabled", async () => {
    const el = await mountHideProcessChat(() => ({
      querying: false,
      messages: [
        message({ id: "u1", message_type: "user_input", display_content: "执行一下" }),
        message({
          id: "e1",
          message_type: "error",
          is_error: true,
          display_content: "上游模型暂时不可用",
        }),
      ],
    }));

    expect(el.querySelector(".process-fold")).toBeNull();
    expect(el.querySelector(".atext.err-text")?.textContent).toContain("上游模型暂时不可用");
  });

  it("docks project_create and project_dispatch cards above the composer instead of inside the chat scroll area", async () => {
    const el = await mountHideProcessChat(() => ({
      querying: true,
      messages: [
        message({ id: "u1", message_type: "user_input", display_content: "帮我建一个 Kinase 项目" }),
      ],
      pendingPermission: {
        request_id: "perm_create",
        tool_name: "project_create",
        operation: "create_project",
        parameters: { name: "Kinase", description: "激酶筛选项目" },
        timeout_seconds: null,
      },
    }));

    const footer = el.querySelector("footer.composer");
    const main = el.querySelector("main");
    expect(main).not.toBeNull();
    expect(footer?.querySelector('[data-testid="composer-permission-dock"] .permission-bubble.assistant-card')).not.toBeNull();
    expect(main?.querySelector(".permission-bubble")).toBeNull();
    expect(el.querySelector(".thinking-hint")).toBeNull();
  });

  it("does not enable hero-empty ambient background or centered composer in Personal Assistant mode", async () => {
    const el = await mountHideProcessChat(() => ({
      messages: [],
      querying: false,
    }));

    expect(el.querySelector(".chat.chat--hero-empty")).toBeNull();
    expect(el.querySelector(".chat-hero-aura.is-active")).toBeNull();
    expect(el.querySelector(".chat-hero-floor.is-active")).toBeNull();
  });

  it("renders centered small-text action notices in chronological order between bubbles (live and completed)", async () => {
    const querying = ref(true);
    const messages = ref<DisplayMessage[]>([
      message({ id: "u1", message_type: "user_input", display_content: "建项目并派发任务" }),
      message({ id: "a1", message_type: "assistant_response", display_content: "好的，先帮你创建项目。" }),
      message({
        id: "t1",
        message_type: "tool_result",
        tool_name: "project_create",
        data: { project_id: "p1", name: "Kinase" },
      }),
      message({ id: "a2", message_type: "assistant_response", display_content: "项目建好了，再发任务过去。" }),
      message({
        id: "t2",
        message_type: "tool_result",
        tool_name: "project_dispatch",
        data: {
          project_id: "p1",
          project_name: "Kinase",
          session_id: "s2",
          created_session: true,
          session_title: "分子对接",
        },
      }),
      message({ id: "a3", message_type: "assistant_response", display_content: "任务已经发过去了。" }),
    ]);

    const el = await mountHideProcessChat(() => ({
      querying: querying.value,
      messages: messages.value,
    }));

    const readSequence = () =>
      Array.from(el.querySelectorAll(".turn.agent .atext, [data-testid='assistant-action-notice']")).map((node) =>
        node.textContent?.trim(),
      );

    // Live turn preserves exact Bubble -> Notice -> Bubble -> Notice -> Bubble order.
    expect(readSequence()).toEqual([
      "好的，先帮你创建项目。",
      "已确认创建项目「Kinase」",
      "项目建好了，再发任务过去。",
      "已确认创建会话「分子对接」并发送消息到项目「Kinase」",
      "任务已经发过去了。",
    ]);

    // Completed / reloaded turn keeps the exact same chronological sequence.
    querying.value = false;
    await nextTick();
    expect(el.querySelector(".process-fold")).toBeNull();
    expect(readSequence()).toEqual([
      "好的，先帮你创建项目。",
      "已确认创建项目「Kinase」",
      "项目建好了，再发任务过去。",
      "已确认创建会话「分子对接」并发送消息到项目「Kinase」",
      "任务已经发过去了。",
    ]);
  });
});
