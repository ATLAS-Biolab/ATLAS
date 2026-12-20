import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import PermissionBubble from "./PermissionBubble.vue";
import type { PermissionRequestPayload } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mount(
  request: PermissionRequestPayload | null,
  onRespond: (decision: boolean) => void = () => {},
): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () => h(PermissionBubble, { request, onRespond }),
  });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.useRealTimers();
});

const baseReq: PermissionRequestPayload = {
  request_id: "perm_1",
  tool_name: "bash",
  operation: "execute",
  parameters: { command: "echo hi" },
  timeout_seconds: 10,
  default_decision: false,
};

describe("PermissionBubble", () => {
  it("renders tool name, operation and params inline (no teleport mask)", async () => {
    const el = mount(baseReq);
    await nextTick();
    expect(el.querySelector(".permission-bubble")).not.toBeNull();
    expect(el.textContent).toContain("bash");
    expect(el.textContent).toContain("execute");
    expect(el.querySelector(".param-preview")?.textContent).toContain("echo hi");
    // No full-screen backdrop/mask — it renders inline, not teleported.
    expect(document.body.querySelector(".dialog-backdrop")).toBeNull();
  });

  it("displays subagent source badge when agent_name or agent_id is present", async () => {
    const el = mount({
      ...baseReq,
      agent_id: "target-discovery-expert",
      agent_name: "靶点发现专家",
      run_id: "run_sub_1",
    });
    await nextTick();
    const tag = el.querySelector("[data-testid='permission-agent-tag']");
    expect(tag?.textContent?.trim()).toBe("靶点发现专家");
  });

  it("emits respond(true) on 允许 and disables further actions", async () => {
    const decisions: boolean[] = [];
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, { request: baseReq, onRespond: (d: boolean) => decisions.push(d) }),
    });
    app.mount(root);
    await nextTick();
    const buttons = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    const allow = buttons[1];
    allow.click();
    await nextTick();
    expect(decisions).toEqual([true]);
    expect(root!.textContent).toContain("已允许");
  });

  it("emits respond(true, 'session') when 本会话 selected and 允许 clicked", async () => {
    const fired: Array<[boolean, string | null]> = [];
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: baseReq,
          onRespond: (d: boolean, r: string | null) => fired.push([d, r]),
        }),
    });
    app.mount(root);
    await nextTick();
    const trigger = root.querySelector<HTMLButtonElement>("[data-testid='remember-select'] .atlas-select-trigger");
    expect(trigger).not.toBeNull();
    trigger!.click();
    await nextTick();
    const sessionOpt = Array.from(document.querySelectorAll<HTMLButtonElement>(".atlas-select-option")).find(
      (btn) => btn.textContent?.includes("本会话不再提示"),
    );
    expect(sessionOpt).not.toBeUndefined();
    sessionOpt!.click();
    await nextTick();
    const buttons = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    buttons[1].click(); // 允许
    await nextTick();
    expect(fired).toEqual([[true, "session"]]);
    expect(root.textContent).toContain("本会话不再提示");
  });

  it("emits respond(false, null) on 拒绝 regardless of remember selection", async () => {
    const fired: Array<[boolean, string | null]> = [];
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: baseReq,
          onRespond: (d: boolean, r: string | null) => fired.push([d, r]),
        }),
    });
    app.mount(root);
    await nextTick();
    const trigger = root.querySelector<HTMLButtonElement>("[data-testid='remember-select'] .atlas-select-trigger");
    trigger!.click();
    await nextTick();
    const globalOpt = Array.from(document.querySelectorAll<HTMLButtonElement>(".atlas-select-option")).find(
      (btn) => btn.textContent?.includes("全局不再提示"),
    );
    globalOpt!.click();
    await nextTick();
    const buttons = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    buttons[0].click(); // 拒绝
    await nextTick();
    expect(fired).toEqual([[false, null]]);
  });

  it("emits timeout (without spoofing respond(false)) on local countdown expiry", async () => {
    vi.useFakeTimers();
    const decisions: boolean[] = [];
    let timedOutCount = 0;
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: { ...baseReq, timeout_seconds: 2, default_decision: false },
          onRespond: (d: boolean) => decisions.push(d),
          onTimeout: () => {
            timedOutCount += 1;
          },
        }),
    });
    app.mount(root);
    await nextTick();
    vi.advanceTimersByTime(2500);
    await nextTick();
    expect(decisions).toEqual([]);
    expect(timedOutCount).toBe(1);
    expect(root.textContent).toContain("已超时");
  });

  it("shows timeout default on countdown title while pending", async () => {
    const el = mount({ ...baseReq, default_decision: false });
    await nextTick();
    const countdown = el.querySelector(".countdown");
    expect(countdown?.getAttribute("title")).toContain("拒绝");
  });

  it("shows project, new session title and full instruction for project_dispatch (ASST-22)", async () => {
    const instruction = "Run docking for target X and summarise the top 3 hits.";
    const el = mount({
      ...baseReq,
      tool_name: "project_dispatch",
      timeout_seconds: null,
      parameters: { project_id: "p1", project_name: "Kinase", instruction, new_title: "Docking" },
    });
    await nextTick();
    const rows = el.querySelector('[data-testid="assistant-action"]');
    expect(rows?.textContent).toContain("Kinase");
    expect(rows?.textContent).toContain("Docking");
    expect(rows?.textContent).toContain(instruction);
    expect(el.querySelector(".param-preview")).toBeNull();
    expect(el.querySelector('[data-testid="remember-select"]')).toBeNull();
    const buttons = el.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    expect(buttons[0].textContent).toContain("跳过");
    expect(buttons[1].textContent).toContain("确认");
  });

  it("hides the existing session ID on the dispatch card", () => {
    const sessionId = "web_0123456789ab";
    const instruction = "Review the notes.\nSummarise the results.";
    const el = mount({
      ...baseReq,
      tool_name: "project_dispatch",
      timeout_seconds: null,
      parameters: { project_name: "Kinase", session_id: sessionId, instruction },
    });
    expect(el.textContent).not.toContain(sessionId);
    expect(el.querySelector(".perm-assistant dd.perm-long")?.textContent).toBe(instruction);
    expect(el.querySelector(".perm-foot-end .perm-actions")).not.toBeNull();
  });

  it("shows name and description for project_create without a remember option", async () => {
    const el = mount({
      ...baseReq,
      tool_name: "project_create",
      timeout_seconds: null,
      parameters: { name: "Kinase", description: "Kinase screening" },
    });
    await nextTick();
    const rows = el.querySelector('[data-testid="assistant-action"]');
    expect(rows?.textContent).toContain("Kinase screening");
    expect(el.querySelector('[data-testid="remember-select"]')).toBeNull();
  });

  it("waits for an explicit choice even when the platform default allows", () => {
    vi.useFakeTimers();
    const respond = vi.fn();
    const el = mount({
      ...baseReq,
      tool_name: "project_dispatch",
      timeout_seconds: null,
      default_decision: true,
    }, respond);
    vi.advanceTimersByTime(120_000);
    expect(respond).not.toHaveBeenCalled();
    expect(el.querySelector(".countdown, .perm-bar")).toBeNull();
    const [skip, confirm] = el.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    expect(skip.textContent).toBe("跳过");
    expect(confirm.textContent).toBe("确认");
    skip.click();
    expect(respond).toHaveBeenCalledExactlyOnceWith(false, null);
  });

  it("displays a 1 / N queue badge when queueCount > 1 and accounts for received_at_ms", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:10Z"));
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: {
            ...baseReq,
            timeout_seconds: 30,
            received_at_ms: new Date("2026-01-01T00:00:00Z").getTime(),
          },
          queueCount: 3,
        }),
    });
    app.mount(root);
    await nextTick();
    expect(root.querySelector("[data-testid='permission-queue-badge']")?.textContent?.trim()).toBe(
      "1 / 3",
    );
    expect(root.querySelector(".countdown")?.textContent?.trim()).toBe("20s");
  });

  it("renders legacy mcp__<group>__<tool> names as <group>:<tool> in the header", () => {
    const el = mount({
      ...baseReq,
      tool_name: "mcp__example__create_analysis_task",
      parameters: { project_id: "p1" },
    });
    expect(el.querySelector(".perm-summary strong")?.textContent?.trim()).toBe(
      "example:create_analysis_task",
    );
  });

  it("emits timeout immediately when a promoted queued card is already expired", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:02:00Z"));
    let timedOutCount = 0;
    const decisions: boolean[] = [];
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: {
            ...baseReq,
            request_id: "perm_expired_q2",
            timeout_seconds: 30,
            received_at_ms: new Date("2026-01-01T00:00:00Z").getTime(),
          },
          onRespond: (d: boolean) => decisions.push(d),
          onTimeout: () => {
            timedOutCount += 1;
          },
        }),
    });
    app.mount(root);
    await nextTick();
    expect(decisions).toEqual([]);
    expect(timedOutCount).toBe(1);
    expect(root.textContent).toContain("已超时");
  });

  it("freezes active head card when server marks timed_out=true", async () => {
    const { ref } = await import("vue");
    const req = ref<PermissionRequestPayload>({ ...baseReq, timeout_seconds: 60 });
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(PermissionBubble, { request: req.value }),
    });
    app.mount(root);
    await nextTick();
    expect(root.querySelectorAll(".perm-actions button")).toHaveLength(2);

    req.value = { ...req.value, timed_out: true };
    await nextTick();
    expect(root.querySelectorAll(".perm-actions button")).toHaveLength(0);
    expect(root.textContent).toContain("已超时");
  });

  it("hides remember selector when allow_remember is false (force_ask / always_confirm)", async () => {
    const el = mount({ ...baseReq, allow_remember: false });
    await nextTick();
    expect(el.querySelector("[data-testid='remember-select']")).toBeNull();
    expect(el.querySelector(".perm-foot-end")).not.toBeNull();
  });

  it("hides global remember option for subagent permission bubbles while keeping session", async () => {
    const el = mount({
      ...baseReq,
      agent_id: "target-discovery-expert",
      agent_name: "靶点发现专家",
    });
    await nextTick();
    const trigger = el.querySelector<HTMLButtonElement>(
      "[data-testid='remember-select'] .atlas-select-trigger",
    );
    expect(trigger).not.toBeNull();
    trigger!.click();
    await nextTick();
    const labels = Array.from(document.querySelectorAll<HTMLButtonElement>(".atlas-select-option")).map(
      (btn) => btn.textContent?.trim() || "",
    );
    expect(labels.some((text) => text.includes("本会话不再提示"))).toBe(true);
    expect(labels.some((text) => text.includes("全局不再提示"))).toBe(false);
  });

  it("emits details-toggle and keeps bubble scrolled into view when expanding details", async () => {
    const toggled: boolean[] = [];
    const scrollIntoView = vi.fn();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: {
            ...baseReq,
            tool_name: "shared_publish",
            parameters: {
              source_path: "/workspace/report.md",
              target_name: "report.md",
              summary: "Long payload summary to guarantee toggle visibility",
            },
          },
          onDetailsToggle: (open: boolean) => toggled.push(open),
        }),
    });
    app.mount(root);
    await nextTick();
    const article = root.querySelector<HTMLElement>(".permission-bubble")!;
    article.scrollIntoView = scrollIntoView;
    const toggleBtn = root.querySelector<HTMLButtonElement>(".param-toggle")!;
    toggleBtn.click();
    await nextTick();
    expect(toggled).toEqual([true]);
    expect(root.querySelector(".perm-params")).not.toBeNull();
    expect(scrollIntoView).toHaveBeenCalledWith({ block: "nearest" });
  });

  it("re-enables buttons when retry_nonce increments after a failed response", async () => {
    const { ref } = await import("vue");
    const req = ref<PermissionRequestPayload>({ ...baseReq, timeout_seconds: 60 });
    const decisions: boolean[] = [];
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(PermissionBubble, {
          request: req.value,
          onRespond: (d: boolean) => decisions.push(d),
        }),
    });
    app.mount(root);
    await nextTick();
    const allow = root.querySelectorAll<HTMLButtonElement>(".perm-actions button")[1];
    allow.click();
    await nextTick();
    expect(decisions).toEqual([true]);
    expect(root.querySelectorAll(".perm-actions button")).toHaveLength(0);

    // Caller signals POST failed by bumping retry_nonce on the same request_id.
    req.value = { ...req.value, retry_nonce: 1 };
    await nextTick();
    const restored = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    expect(restored).toHaveLength(2);
    restored[0].click();
    await nextTick();
    expect(decisions).toEqual([true, false]);
  });

  it("prevents double-submission on explicitChoice cards while request is in flight", async () => {
    const { ref } = await import("vue");
    const req = ref<PermissionRequestPayload>({
      ...baseReq,
      tool_name: "project_dispatch",
      timeout_seconds: null,
      parameters: { project_name: "Kinase", instruction: "Run docking" },
    });
    const respond = vi.fn();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(PermissionBubble, { request: req.value, onRespond: respond }),
    });
    app.mount(root);
    await nextTick();
    const [, confirm] = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    confirm.click();
    confirm.click();
    await nextTick();
    expect(respond).toHaveBeenCalledTimes(1);

    // Failed POST bumps retry_nonce and re-enables actions.
    req.value = { ...req.value, retry_nonce: 1 };
    await nextTick();
    const [, confirmRetry] = root.querySelectorAll<HTMLButtonElement>(".perm-actions button");
    expect(confirmRetry.disabled).toBe(false);
    confirmRetry.click();
    expect(respond).toHaveBeenCalledTimes(2);
  });
});
