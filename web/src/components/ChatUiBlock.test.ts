import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChatUiBlock from "./ChatUiBlock.vue";
import { clearMintedRawUrls } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";
import type { UiBlock } from "@/types/message";

vi.mock("chart.js", () => {
  class Chart {
    static register() {}
    destroy() {}
    constructor() {}
  }
  return { Chart, registerables: [] };
});

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mount(block: UiBlock): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(ChatUiBlock, { block }) });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  setActivePinia(undefined as never);
  clearMintedRawUrls();
  vi.unstubAllGlobals();
});

describe("ChatUiBlock legacy display kinds", () => {
  it("renders legacy table including empty rows without dumping raw json", async () => {
    const el = mount({
      kind: "table",
      title: "Empty Table",
      payload: { columns: ["Name", "Score"], rows: [] },
    });
    await nextTick();
    expect(el.querySelectorAll("table th").length).toBe(2);
    expect(el.querySelector("pre")).toBeNull();
  });

  it("renders legacy sar_matrix as a table", async () => {
    const el = mount({
      kind: "sar_matrix",
      payload: { columns: ["R1", "IC50"], rows: [{ R1: "Me", IC50: "4 nM" }] },
    });
    await nextTick();
    expect(el.querySelector("table td")?.textContent).toBe("Me");
  });

  it("renders thumbs gallery", async () => {
    const el = mount({
      kind: "thumbs",
      payload: { items: [{ src: "/workspace/a.png", title: "A", caption: "cap" }] },
    });
    await nextTick();
    expect(el.querySelector(".thumbs figure img")?.getAttribute("src")).toBe("/workspace/a.png");
    expect(el.querySelector(".t-title")?.textContent).toBe("A");
    expect(el.querySelector(".t-caption")?.textContent).toBe("cap");
  });

  it("mints signed raw URLs for workspace thumbs and uses them in lightbox", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuthStore(pinia).authSessionId = "tok_live";

    const mintedCalls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        mintedCalls.push(url);
        const parsed = new URL(url, "https://atlas.test");
        const path = parsed.searchParams.get("path") || "";
        const projectId = parsed.searchParams.get("project_id") || "";
        return new Response(
          JSON.stringify({
            url: `/api/filesystem/raw?path=${encodeURIComponent(path)}&project_id=${projectId}&access_token=sig`,
            expires_at: Math.floor(Date.now() / 1000) + 3600,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatUiBlock, {
          projectId: "proj_timp1",
          block: {
            kind: "thumbs",
            payload: {
              items: [
                { src: "/workspace/timp1/timp1_mech.png", title: "TIMP-1 机制" },
                { src: "timp1/timp1_mmp3_complex.png", title: "复合物结构" },
                { src: "https://example.com/ext.png", title: "外部图" },
              ],
            },
          },
        }),
    });
    app.use(pinia);
    app.mount(root);

    // Before mint resolves, workspace images must not issue bare /workspace/... requests.
    const initialSrcs = [...root.querySelectorAll(".thumbs img")].map((i) => i.getAttribute("src"));
    expect(initialSrcs).toEqual(["https://example.com/ext.png"]);

    await vi.waitFor(() => {
      expect(root?.querySelectorAll(".thumbs img").length).toBe(3);
    });

    const srcs = [...root.querySelectorAll(".thumbs img")].map((i) => i.getAttribute("src"));
    expect(srcs[0]).toBe(
      "/api/filesystem/raw?path=%2Fworkspace%2Ftimp1%2Ftimp1_mech.png&project_id=proj_timp1&access_token=sig",
    );
    expect(srcs[1]).toBe(
      "/api/filesystem/raw?path=%2Fworkspace%2Ftimp1%2Ftimp1_mmp3_complex.png&project_id=proj_timp1&access_token=sig",
    );
    expect(srcs[2]).toBe("https://example.com/ext.png");
    expect(mintedCalls).toHaveLength(2);
    expect(mintedCalls.every((u) => u.includes("project_id=proj_timp1"))).toBe(true);

    // Clicking the first thumbnail opens lightbox with the signed URL (not bare /workspace/...).
    (root.querySelector(".thumb-zoom") as HTMLButtonElement).click();
    await nextTick();
    const lightboxImg = document.querySelector(".svg-lightbox img");
    expect(lightboxImg?.getAttribute("src")).toBe(srcs[0]);
  });

  it("mints session-scoped raw URLs and shows fallback on mint failure", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuthStore(pinia).authSessionId = "tok_sess";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("missing.png")) {
          return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
        }
        return new Response(
          JSON.stringify({
            url: "/api/filesystem/raw?path=%2Fworkspace%2Fok.png&session_id=web_9&access_token=sig",
            expires_at: Math.floor(Date.now() / 1000) + 3600,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatUiBlock, {
          sessionId: "web_9",
          block: {
            kind: "thumbs",
            payload: {
              items: [
                { src: "/workspace/ok.png", title: "OK" },
                { src: "/workspace/missing.png", title: "Missing" },
              ],
            },
          },
        }),
    });
    app.use(pinia);
    app.mount(root);

    await vi.waitFor(() => {
      expect(root?.querySelector(".thumb-fallback.is-error")).not.toBeNull();
    });
    expect(root.querySelectorAll(".thumbs img").length).toBe(1);
    expect(root.querySelector(".thumbs img")?.getAttribute("src")).toContain("session_id=web_9");
    const buttons = root.querySelectorAll<HTMLButtonElement>(".thumb-zoom");
    expect(buttons[0].disabled).toBe(false);
    expect(buttons[1].disabled).toBe(true);
  });

  it("renders files list and emits open-file on click", async () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    const opened: string[] = [];
    app = createApp({
      render: () =>
        h(ChatUiBlock, {
          block: { kind: "files", payload: { items: [{ title: "r.md", path: "/workspace/r.md" }] } },
          onOpenFile: (p: string) => opened.push(p),
        }),
    });
    app.mount(root);
    await nextTick();
    expect(root.querySelector(".f-title")?.textContent).toBe("r.md");
    (root.querySelector(".file-link") as HTMLElement).click();
    expect(opened).toEqual(["/workspace/r.md"]);
  });

  it("renders info callout with level class", async () => {
    const el = mount({
      kind: "info",
      payload: { level: "warning", title: "Heads up", body: "low quota" },
    });
    await nextTick();
    expect(el.querySelector(".info-callout.level-warning")).not.toBeNull();
    expect(el.querySelector(".info-callout strong")?.textContent).toBe("Heads up");
    expect(el.querySelector(".info-callout p")?.textContent).toBe("low quota");
  });

  it("renders a Chart.js canvas for bar series", async () => {
    const el = mount({
      kind: "chart",
      payload: {
        type: "bar",
        series: [{ name: "s", data: [{ x: "a", y: 2 }, { x: "b", y: 4 }] }],
      },
    });
    await vi.waitFor(() => {
      expect(el.querySelector(".chart canvas")).not.toBeNull();
    });
    expect(el.querySelector(".viz-dl")).not.toBeNull();
  });

  it("renders a sanitized svg schematic", async () => {
    const el = mount({
      kind: "svg",
      title: "Flow",
      payload: {
        svg: `<svg viewBox="0 0 680 120" onclick="evil()"><script>alert(1)</script>
          <rect x="40" y="40" width="80" height="44" fill="#EEF2FE"/></svg>`,
      },
    });
    await nextTick();
    expect(el.querySelector(".chat-svg svg")).not.toBeNull();
    expect(el.querySelector(".chat-svg rect")).not.toBeNull();
    expect(el.querySelector(".viz-dl")).not.toBeNull();
    expect(el.querySelector(".chat-svg script")).toBeNull();
    expect(el.querySelector(".chat-svg [onclick]")).toBeNull();
  });

  it("renders a Chart.js canvas for pie", async () => {
    const el = mount({
      kind: "chart",
      payload: { type: "pie", series: [{ name: "s", data: [{ x: "a", y: 1 }] }] },
    });
    await vi.waitFor(() => {
      expect(el.querySelector(".chart canvas")).not.toBeNull();
    });
    expect(el.querySelector("pre")).toBeNull();
  });
});

describe("ChatUiBlock interactive feedback kinds", () => {
  function mountWithFeedback(
    block: UiBlock,
    extra: Record<string, unknown> = {},
  ): { el: HTMLElement; feedback: string[]; vm: any } {
    root = document.createElement("div");
    document.body.appendChild(root);
    const feedback: string[] = [];
    let vm: any = null;
    app = createApp({
      render: () =>
        h(ChatUiBlock, {
          block,
          ...extra,
          onFeedback: (v: string) => feedback.push(v),
          ref: (instance: any) => {
            vm = instance;
          },
        }),
    });
    app.mount(root);
    return { el: root!, feedback, vm };
  }

  it("feedback.confirm emits confirm/cancel labels", async () => {
    const { el, feedback } = mountWithFeedback({
      kind: "feedback.confirm",
      payload: { prompt: "确认删除？", confirm_label: "删除", cancel_label: "取消", danger: true },
    });
    await nextTick();
    expect(el.querySelector(".feedback.confirm.danger")).not.toBeNull();
    (el.querySelector(".confirm-cancel") as HTMLElement).click();
    (el.querySelector(".confirm-ok") as HTMLElement).click();
    expect(feedback).toEqual(["取消", "删除"]);
  });

  it("feedback.multi_select renders options and enforces max_select via state", async () => {
    const { el, feedback, vm } = mountWithFeedback({
      kind: "feedback.multi_select",
      payload: { prompt: "保留", options: ["A", "B", "C"], min_select: 1, max_select: 2 },
    });
    await nextTick();
    expect(el.textContent).not.toContain("feedback.multi_select");
    expect(el.querySelector(".feedback-prompt")?.textContent).toBe("保留");
    const checkboxes = Array.from(el.querySelectorAll<HTMLInputElement>(".ms-option input"));
    expect(checkboxes.length).toBe(3);
    // 通过暴露的测试缝直接设置选中状态
    vm.multiSelectChosen = ["A", "C"];
    await nextTick();
    // max_select=2 → 未选的 B 应被禁用
    expect(checkboxes[1].disabled).toBe(true);
    expect(checkboxes[0].disabled).toBe(false);
    // 提交按钮可用并回传排序后的拼接串
    expect(vm.multiSelectCanSubmit).toBe(true);
    vm.submitMultiSelect();
    expect(feedback).toEqual(["A, C"]);
    // 提交后清空
    expect(vm.multiSelectChosen).toEqual([]);
  });

  it("feedback.multi_select submit disabled below min_select", async () => {
    const { el, vm } = mountWithFeedback({
      kind: "feedback.multi_select",
      payload: { options: ["A", "B"], min_select: 1 },
    });
    await nextTick();
    const submit = el.querySelector(".ms-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(vm.multiSelectCanSubmit).toBe(false);
    vm.submitMultiSelect();
    // 低于 min_select 不应回传
    expect(vm.multiSelectChosen).toEqual([]);
  });

  it("feedback.text_input submits trimmed text and clears", async () => {
    const { el, feedback, vm } = mountWithFeedback({
      kind: "feedback.text_input",
      payload: { prompt: "备注", placeholder: "输入…", multiline: true, max_length: 100 },
    });
    await nextTick();
    expect(el.querySelector("textarea.ti-control")).not.toBeNull();
    const submit = el.querySelector(".ti-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    vm.textValue = "  hello  ";
    await nextTick();
    expect(submit.disabled).toBe(false);
    vm.submitTextInput();
    expect(feedback).toEqual(["hello"]);
    expect(vm.textValue).toBe("");
  });

  it("feedback.text_input renders single-line input when multiline absent", async () => {
    const { el } = mountWithFeedback({
      kind: "feedback.text_input",
      payload: { prompt: "搜索" },
    });
    await nextTick();
    expect(el.querySelector("textarea.ti-control")).toBeNull();
    expect(el.querySelector("input.ti-control")).not.toBeNull();
  });

  it("feedback.date_input submits chosen date", async () => {
    const { el, feedback, vm } = mountWithFeedback({
      kind: "feedback.date_input",
      payload: { prompt: "选择日期", min: "2026-01-01", max: "2026-12-31" },
    });
    await nextTick();
    const control = el.querySelector(".di-control") as HTMLInputElement;
    expect(control.getAttribute("min")).toBe("2026-01-01");
    const submit = el.querySelector(".di-submit") as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    vm.dateValue = "2026-07-07";
    await nextTick();
    expect(submit.disabled).toBe(false);
    vm.submitDateInput();
    expect(feedback).toEqual(["2026-07-07"]);
  });

  it("feedback.date_range submits joined range and rejects inverted range", async () => {
    const { el, feedback, vm } = mountWithFeedback({
      kind: "feedback.date_range",
      payload: { prompt: "区间", default_start: "2026-07-01", default_end: "2026-07-07" },
    });
    await nextTick();
    const submit = el.querySelector(".dr-submit") as HTMLButtonElement;
    // default 已填，submit 应可用
    expect(submit.disabled).toBe(false);
    vm.submitDateRange();
    expect(feedback).toEqual(["2026-07-01, 2026-07-07"]);
    // 反转区间 → submit 禁用
    vm.dateStart = "2026-07-09";
    vm.dateEnd = "2026-07-01";
    await nextTick();
    expect(submit.disabled).toBe(true);
  });

  it("workflow.node_editor renders nodes/edges and editable submit", async () => {
    const { el, feedback, vm } = mountWithFeedback({
      kind: "workflow.node_editor",
      payload: {
        prompt: "确认工作流",
        nodes: [
          { id: "n1", label: "检索", status: "done" },
          { id: "n2", label: "分析" },
        ],
        edges: [{ from: "n1", to: "n2" }],
        editable: true,
      },
    });
    await nextTick();
    // 节点渲染
    expect(el.querySelectorAll(".wf-svg .wf-node").length).toBe(2);
    expect(el.querySelectorAll(".wf-svg .wf-edge").length).toBe(1);
    // done 状态类
    expect(el.querySelector(".wf-node.st-done")).not.toBeNull();
    // editable → 出现勾选区与提交按钮
    const submit = el.querySelector(".wf-submit") as HTMLButtonElement;
    expect(submit).not.toBeNull();
    expect(submit.disabled).toBe(true);
    vm.wfChosen = ["n2", "n1"];
    await nextTick();
    expect(submit.disabled).toBe(false);
    vm.submitWorkflow();
    expect(feedback).toEqual(["n1, n2"]);
    expect(vm.wfChosen).toEqual([]);
  });

  it("workflow.node_editor hides edit controls when not editable", async () => {
    const { el } = mountWithFeedback({
      kind: "workflow.node_editor",
      payload: { prompt: "查看", nodes: [{ id: "n1", label: "a" }] },
    });
    await nextTick();
    expect(el.querySelector(".wf-svg")).not.toBeNull();
    expect(el.querySelector(".wf-edit")).toBeNull();
  });
});
