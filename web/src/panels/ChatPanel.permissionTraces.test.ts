import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { SubagentRunState } from "@/types/stream";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function message(partial: Partial<DisplayMessage> & Pick<DisplayMessage, "id" | "message_type">) {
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

async function mountPanel(
  messagesList: DisplayMessage[],
  querying = true,
  subagentRunsMap?: Record<string, SubagentRunState>,
) {
  root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth1", "admin", null, "admin", "admin");

  const messages = ref<DisplayMessage[]>(messagesList);
  const subagentRuns = ref<Record<string, SubagentRunState>>(subagentRunsMap ?? {});
  const modelValue = ref("");

  app = createApp({
    render: () =>
      h(ChatPanel, {
        modelValue: modelValue.value,
        "onUpdate:modelValue": (v: string) => {
          modelValue.value = v;
        },
        messages: messages.value,
        subagentRuns: subagentRuns.value,
        pendingPermission: null,
        sessionId: "s1",
        querying,
      }),
  });
  app.use(pinia);
  app.mount(root);
  await nextTick();
  return root;
}

describe("ChatPanel permission outcome traces", () => {
  it("renders declined, timed-out, and policy-denied tool traces with accurate titles and .err state", async () => {
    const el = await mountPanel(
      [
        message({ id: "u1", message_type: "user_input", display_content: "run commands" }),
        message({
          id: "t1",
          message_type: "tool_result",
          tool_name: "bash",
          display_content: "用户已拒绝",
          is_error: true,
          data: { code: "user_declined", summary: "用户已拒绝" },
        }),
        message({
          id: "t2",
          message_type: "tool_result",
          tool_name: "tool_call",
          display_content: "授权超时",
          is_error: true,
          data: {
            code: "permission_timeout",
            summary: "授权超时",
            deferred_tool: "example:get_quota",
          },
        }),
        message({
          id: "t3",
          message_type: "tool_result",
          tool_name: "file_write",
          display_content: "策略已禁止",
          is_error: true,
          data: { code: "policy_denied", summary: "策略已禁止" },
        }),
      ],
      true,
    );

    const traces = Array.from(el.querySelectorAll<HTMLElement>(".trace"));
    expect(traces).toHaveLength(3);
    expect(traces.every((node) => node.classList.contains("err"))).toBe(true);

    const titles = traces.map((node) => node.querySelector(".trace-title")?.textContent?.trim());
    expect(titles).toEqual([
      "已拒绝 bash",
      "授权超时 example:get_quota",
      "已禁止 file_write",
    ]);
  });

  it("uses English titles under en-US locale and marks folded process traces with .err", async () => {
    setLocalePreference("en-US");
    const el = await mountPanel(
      [
        message({ id: "u1", message_type: "user_input", display_content: "run command" }),
        message({
          id: "t1",
          message_type: "tool_result",
          tool_name: "bash",
          display_content: "Declined by user",
          is_error: true,
          data: { code: "user_declined", summary: "Declined by user" },
        }),
        message({
          id: "a1",
          message_type: "assistant_response",
          display_content: "Okay, I skipped that command.",
        }),
      ],
      false,
    );

    const foldBtn = el.querySelector<HTMLButtonElement>(".process-sum");
    expect(foldBtn).not.toBeNull();
    foldBtn!.click();
    await nextTick();

    const trace = el.querySelector<HTMLElement>(".process-trace");
    expect(trace).not.toBeNull();
    expect(trace!.classList.contains("err")).toBe(true);
    expect(trace!.querySelector(".k")?.textContent?.trim()).toBe("Declined bash");
  });

  it("does not highlight normal bash command failures in red while keeping other tool errors red", async () => {
    const el = await mountPanel(
      [
        message({ id: "u1", message_type: "user_input", display_content: "inspect workspace" }),
        message({
          id: "t-bash",
          message_type: "tool_result",
          tool_name: "bash",
          display_content: "ls: cannot access 'struct/': No such file or directory",
          is_error: true,
          data: { summary: "bash exit 2: ls: cannot access 'struct/'" },
        }),
        message({
          id: "t-fetch",
          message_type: "tool_result",
          tool_name: "url_fetch",
          display_content: "fetch blocked",
          is_error: true,
          data: { summary: "fetch blocked" },
        }),
      ],
      true,
    );

    const traces = Array.from(el.querySelectorAll<HTMLElement>(".trace"));
    expect(traces).toHaveLength(2);
    expect(traces[0].classList.contains("err")).toBe(false);
    expect(traces[0].querySelector(".trace-title")?.textContent?.trim()).toBe("已执行命令");
    expect(traces[1].classList.contains("err")).toBe(true);
    expect(traces[1].querySelector(".trace-title")?.textContent?.trim()).toBe("已访问网页");
  });

  it("aligns outer subagent card tool progress labels with inner localized trace labels", async () => {
    const el = await mountPanel(
      [message({ id: "u1", message_type: "user_input", display_content: "research TIMP1" })],
      true,
      {
        run_1: {
          runId: "run_1",
          sessionId: "web_sub_run_1",
          agentId: "target-discovery-expert",
          status: "running",
          progress: "",
          output: "",
          messages: [
            message({
              id: "s1-res",
              session_id: "web_sub_run_1",
              message_type: "tool_result",
              tool_name: "web_search",
              display_content: "done",
            }),
          ],
        },
        run_2: {
          runId: "run_2",
          sessionId: "web_sub_run_2",
          agentId: "med-chem-info-expert",
          status: "running",
          progress: "",
          output: "",
          messages: [
            message({
              id: "s2-call",
              session_id: "web_sub_run_2",
              message_type: "tool_call",
              tool_name: "web_search",
              display_content: "",
            }),
          ],
        },
        run_3: {
          runId: "run_3",
          sessionId: "web_sub_run_3",
          agentId: "pathway-mechanism-analyst",
          status: "running",
          progress: "",
          output: "",
          messages: [
            message({
              id: "s3-res",
              session_id: "web_sub_run_3",
              message_type: "tool_result",
              tool_name: "ls",
              display_content: "",
            }),
          ],
        },
        run_4: {
          runId: "run_4",
          sessionId: "web_sub_run_4",
          agentId: "clinical-literature-expert",
          status: "running",
          progress: "",
          output: "",
          messages: [
            message({
              id: "s4-call",
              session_id: "web_sub_run_4",
              message_type: "tool_call",
              tool_name: "pubmed_search",
              display_content: "",
            }),
          ],
        },
      },
    );

    const previews = Array.from(el.querySelectorAll<HTMLElement>(".subagent-card-meta")).map(
      (node) => node.textContent?.trim(),
    );
    expect(previews).toEqual([
      "已搜索网页",
      "搜索网页",
      "已浏览目录",
      "调用 pubmed_search",
    ]);
  });
});
