import { createApp, defineComponent, h, nextTick } from "vue";
import { createPinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ImageCanvasBoard from "./ImageCanvasBoard.vue";
import { registerComposerInsert } from "@/composables/useComposerInsert";
import {
  addCanvasImage,
  addCanvasMark,
  bindImageCanvas,
  imageCanvas,
  resetImageCanvas,
  updateCanvasMark,
} from "@/composables/useImageCanvas";
import { clearMintedRawUrls } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
let inserted = "";
let savedRegionsCalls: Array<{
  document: {
    version: number;
    source: string;
    source_size: { width: number; height: number };
    regions: Array<{ id: number; shape: string; instruction: string }>;
  };
  project_id: string | null;
  session_id: string | null;
}> = [];

function stubCanvasFetch(extra?: (url: string, init?: RequestInit) => Response | null) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      const url = String(input);
      if (extra) {
        const custom = extra(url, init);
        if (custom) return custom;
      }
      if (url === "/api/image-canvas/regions") {
        const parsed = JSON.parse(String(init?.body || "{}")) as (typeof savedRegionsCalls)[number];
        savedRegionsCalls.push(parsed);
        const hash = String(savedRegionsCalls.length).padStart(8, "a");
        const path = `/workspace/.atlas/image-regions/demo.regions.${hash}.json`;
        return new Response(JSON.stringify({ path, size: 128 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/filesystem/raw-url")) {
        return new Response(
          JSON.stringify({
            url: `https://files.example/${encodeURIComponent(url)}`,
            expires_at: Math.floor(Date.now() / 1000) + 3600,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      });
    }),
  );
}

beforeEach(() => {
  savedRegionsCalls = [];
  stubCanvasFetch();
  let blobSeq = 0;
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: () => `blob:test-${++blobSeq}`,
    revokeObjectURL: () => {},
  });
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  inserted = "";
  resetImageCanvas();
  clearMintedRawUrls();
  vi.unstubAllGlobals();
});

function box(el: Element, width: number, height: number, left = 0, top = 0) {
  el.getBoundingClientRect = () =>
    ({
      x: left,
      y: top,
      left,
      top,
      width,
      height,
      right: left + width,
      bottom: top + height,
      toJSON: () => ({}),
    }) as DOMRect;
}

function mountBoard() {
  root = document.createElement("div");
  document.body.appendChild(root);
  const Host = defineComponent({
    setup() {
      useAuthStore().setSession("token", "ada", "csrf");
      registerComposerInsert((text) => {
        inserted = text;
      });
      return () => h(ImageCanvasBoard, { sessionId: "s1" });
    },
  });
  app = createApp(Host);
  app.use(createPinia());
  app.mount(root);
}

function pointer(type: string, x: number, y: number) {
  return new PointerEvent(type, { bubbles: true, button: 0, clientX: x, clientY: y, pointerId: 1 });
}

function setLoadedSize(width = 400, height = 200) {
  const image = root?.querySelector("img");
  if (!image) throw new Error(root?.textContent?.replace(/\s+/g, " ").slice(0, 400) || "no image");
  Object.defineProperty(image, "complete", { configurable: true, value: true });
  Object.defineProperty(image, "naturalWidth", { configurable: true, value: width });
  Object.defineProperty(image, "naturalHeight", { configurable: true, value: height });
}

describe("ImageCanvasBoard", () => {
  it("circles a region, writes the edit into the composer via ↑, and clears marks", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await vi.waitUntil(() => Boolean(root?.querySelector("img")), { timeout: 1000 });

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    const node = root?.querySelector<HTMLElement>(".image-canvas-node");
    expect(node).toBeTruthy();
    if (!board || !node) return;
    box(board, 800, 600);
    box(node, 320, 240, 40, 40);

    root?.querySelector<HTMLButtonElement>("[data-canvas-tool='rect']")?.click();
    node.dispatchEvent(pointer("pointerdown", 80, 80));
    board.dispatchEvent(pointer("pointermove", 200, 160));
    board.dispatchEvent(pointer("pointerup", 200, 160));
    await nextTick();

    expect(root?.querySelector(".image-canvas-badge")?.textContent?.trim()).toBe("1");
    expect(root?.querySelectorAll("svg.image-canvas-marks rect")).toHaveLength(1);
    const input = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    expect(input).toBeTruthy();
    expect(input?.classList.contains("atlas-input")).toBe(true);
    expect(document.activeElement).toBe(input);
    const sendBtn = root?.querySelector<HTMLButtonElement>("[data-popover-action='send']");
    expect(sendBtn?.disabled).toBe(true);

    if (!input) return;
    input.value = "make the title blue";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(sendBtn?.disabled).toBe(false);

    setLoadedSize(400, 200);
    sendBtn?.click();
    await vi.waitUntil(() => inserted.includes("image-edit:"));

    expect(savedRegionsCalls).toHaveLength(1);
    expect(savedRegionsCalls[0]?.session_id).toBe("s1");
    expect(savedRegionsCalls[0]?.document).toMatchObject({
      version: 1,
      source: "/workspace/generated/demo.png",
      source_size: { width: 400, height: 200 },
    });
    expect(savedRegionsCalls[0]?.document.regions).toEqual([
      expect.objectContaining({ shape: "rect", instruction: "make the title blue" }),
    ]);
    expect(inserted).toContain("```image-edit:/workspace/generated/demo.png");
    expect(inserted).toContain(
      "regions: /workspace/.atlas/image-regions/demo.regions.aaaaaaa1.json",
    );
    await nextTick();
    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();
    expect(root?.textContent).not.toContain("预览加载失败");
  });

  it("sends only the active mark via popover ↑ and sends all marks together via toolbar ↑", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await vi.waitUntil(() => Boolean(root?.querySelector("img")), { timeout: 1000 });
    setLoadedSize(400, 200);

    addCanvasMark({ kind: "point", x: 0.2, y: 0.3 });
    await nextTick();
    const firstInput = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    if (!firstInput) throw new Error("missing first popover input");
    firstInput.value = "change header";
    firstInput.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();

    root?.querySelector<HTMLButtonElement>("[data-popover-action='confirm']")?.click();
    await nextTick();
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();
    expect(root?.querySelectorAll(".image-canvas-badge")).toHaveLength(1);

    addCanvasMark({ kind: "point", x: 0.6, y: 0.7 });
    await nextTick();
    const secondInput = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    if (!secondInput) throw new Error("missing second popover input");
    secondInput.value = "label this node";
    secondInput.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();

    // Popover ↑ sends only mark #2 and leaves confirmed mark #1 on the canvas.
    root?.querySelector<HTMLButtonElement>("[data-popover-action='send']")?.click();
    await vi.waitUntil(() => inserted.includes("label this node"));

    expect(savedRegionsCalls).toHaveLength(1);
    expect(savedRegionsCalls[0]?.document.regions).toEqual([
      expect.objectContaining({ id: 2, shape: "point", instruction: "label this node" }),
    ]);
    expect(inserted).toContain("- #2 point: label this node");
    expect(inserted).not.toContain("#1");
    await nextTick();
    expect(imageCanvas.doc.nodes[0]?.marks.map((m) => m.n)).toEqual([1]);
    expect(root?.querySelectorAll(".image-canvas-badge")).toHaveLength(1);

    // Add another mark and send all remaining marks together via toolbar ↑.
    addCanvasMark({ kind: "point", x: 0.8, y: 0.8 });
    await nextTick();
    const thirdInput = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    if (!thirdInput) throw new Error("missing third popover input");
    thirdInput.value = "darken border";
    thirdInput.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();

    root?.querySelector<HTMLButtonElement>("[data-action='handoff']")?.click();
    await vi.waitUntil(() => inserted.includes("darken border"));

    expect(savedRegionsCalls).toHaveLength(2);
    expect(savedRegionsCalls[1]?.document.regions).toEqual([
      expect.objectContaining({ id: 1, shape: "point", instruction: "change header" }),
      expect.objectContaining({ id: 2, shape: "point", instruction: "darken border" }),
    ]);
    expect(inserted).toContain("- #1 point: change header");
    expect(inserted).toContain("- #2 point: darken border");
    await nextTick();
    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
  });

  it("removes a mark via ×, drops empty marks on Escape, and reopens confirmed pins on click", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    addCanvasMark({ kind: "point", x: 0.2, y: 0.2 });
    await nextTick();
    const emptyInput = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    emptyInput?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await nextTick();
    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();

    addCanvasMark({ kind: "point", x: 0.4, y: 0.4 });
    await nextTick();
    const noteInput = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    if (!noteInput) throw new Error("missing note input");
    noteInput.value = "keep me";
    noteInput.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    noteInput.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await nextTick();
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();

    root?.querySelector<HTMLButtonElement>(".image-canvas-badge")?.click();
    await nextTick();
    const reopened = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    expect(reopened?.value).toBe("keep me");

    root?.querySelector<HTMLButtonElement>(".image-canvas-badge-close")?.click();
    await nextTick();
    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();
  });

  it("hides confirmed mark geometry and reveals it again when clicking the bubble", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    const node = root?.querySelector<HTMLElement>(".image-canvas-node");
    if (!board || !node) throw new Error("missing canvas");
    box(board, 800, 600);
    box(node, 320, 240, 40, 40);

    root?.querySelector<HTMLButtonElement>("[data-canvas-tool='rect']")?.click();
    node.dispatchEvent(pointer("pointerdown", 80, 80));
    board.dispatchEvent(pointer("pointermove", 200, 160));
    board.dispatchEvent(pointer("pointerup", 200, 160));
    await nextTick();

    expect(root?.querySelectorAll("svg.image-canvas-marks rect")).toHaveLength(1);
    const input = root?.querySelector<HTMLInputElement>(".image-canvas-popover-input");
    if (!input) throw new Error("missing popover input");
    expect(input.classList.contains("atlas-input")).toBe(true);
    input.value = "recolor box";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();

    root?.querySelector<HTMLButtonElement>("[data-popover-action='confirm']")?.click();
    await nextTick();

    expect(root?.querySelectorAll(".image-canvas-badge")).toHaveLength(1);
    expect(root?.querySelectorAll("svg.image-canvas-marks rect")).toHaveLength(0);
    expect(root?.querySelector(".image-canvas-popover")).toBeNull();

    root?.querySelector<HTMLButtonElement>(".image-canvas-badge")?.click();
    await nextTick();
    expect(root?.querySelectorAll("svg.image-canvas-marks rect")).toHaveLength(1);
    expect(root?.querySelector(".image-canvas-popover")).toBeTruthy();
  });

  it("positions the popover below the drawn rect without overlapping it in DOM", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    const stage = root?.querySelector<HTMLElement>(".image-canvas-stage");
    const node = root?.querySelector<HTMLElement>(".image-canvas-node");
    if (!board || !stage || !node) throw new Error("missing canvas");
    Object.defineProperty(stage, "clientWidth", { configurable: true, value: 800 });
    Object.defineProperty(stage, "clientHeight", { configurable: true, value: 600 });
    Object.defineProperty(node, "offsetWidth", { configurable: true, value: 320 });
    Object.defineProperty(node, "offsetHeight", { configurable: true, value: 240 });
    box(board, 800, 600);
    box(node, 320, 240, 240, 180);

    root?.querySelector<HTMLButtonElement>("[data-canvas-tool='rect']")?.click();
    node.dispatchEvent(pointer("pointerdown", 280, 220));
    board.dispatchEvent(pointer("pointermove", 400, 300));
    board.dispatchEvent(pointer("pointerup", 400, 300));
    await nextTick();

    const popover = root?.querySelector<HTMLElement>(".image-canvas-popover");
    expect(popover).toBeTruthy();
    expect(Number.parseInt(popover?.style.top || "0", 10)).toBeGreaterThan(300);
  });

  it("shows a quick-send button on the toolbar once marks are confirmed", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await vi.waitUntil(() => Boolean(root?.querySelector("img")), { timeout: 1000 });
    setLoadedSize(400, 200);

    expect(root?.querySelector("[data-action='handoff']")).toBeNull();
    addCanvasMark({ kind: "point", x: 0.5, y: 0.5 });
    const mark = imageCanvas.doc.nodes[0]?.marks[0];
    if (mark) updateCanvasMark(mark.id, "fix axis label");
    await nextTick();
    root?.querySelector<HTMLButtonElement>("[data-popover-action='confirm']")?.click();
    await nextTick();

    const toolbarSend = root?.querySelector<HTMLButtonElement>("[data-action='handoff']");
    expect(toolbarSend).toBeTruthy();
    toolbarSend?.click();
    await vi.waitUntil(() => inserted.includes("fix axis label"));
    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
    await nextTick();
    expect(root?.querySelector("[data-action='handoff']")).toBeNull();
  });

  it("keeps the image list in sessionStorage without persisting mark history", async () => {
    bindImageCanvas("s1");
    addCanvasImage("/workspace/generated/demo.png");
    addCanvasMark({ kind: "point", x: 0.5, y: 0.5 });
    const mark = imageCanvas.doc.nodes[0]?.marks[0];
    if (mark) updateCanvasMark(mark.id, "ephemeral note");

    imageCanvas.sessionId = "";
    bindImageCanvas("s1");
    expect(imageCanvas.doc.nodes.map((n) => n.path)).toEqual(["/workspace/generated/demo.png"]);
    expect(imageCanvas.doc.nodes[0]?.marks).toEqual([]);
  });

  it("refetches when a cached preview answers 304 with no bytes", async () => {
    let imageFetches = 0;
    stubCanvasFetch((url, init) => {
      if (url.includes("/api/filesystem/raw-url")) return null;
      imageFetches += 1;
      if (imageFetches === 1) return new Response(null, { status: 304 });
      expect(init?.cache).toBe("no-store");
      return new Response(new Uint8Array([137, 80, 78, 71]), {
        status: 200,
        headers: { "Content-Type": "image/png" },
      });
    });
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: () => "blob:revalidated",
      revokeObjectURL: () => {},
    });
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await vi.waitUntil(() => root?.querySelector("img")?.getAttribute("src") === "blob:revalidated");
    expect(imageFetches).toBe(2);
    expect(root?.textContent).not.toContain("预览加载失败");
  });

  it("drops a numbered mark on click", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    const node = root?.querySelector<HTMLElement>(".image-canvas-node");
    expect(node).toBeTruthy();
    if (!board || !node) return;
    box(board, 800, 600);
    box(node, 320, 240, 40, 40);

    expect(root?.querySelector("[data-canvas-tool='point']")).toBeNull();
    expect(root?.textContent).not.toContain("清空");
    root?.querySelector<HTMLButtonElement>("[data-canvas-tool='rect']")?.click();
    node.dispatchEvent(pointer("pointerdown", 80, 80));
    board.dispatchEvent(pointer("pointerup", 82, 81));
    await nextTick();

    const mark = imageCanvas.doc.nodes[0]?.marks[0];
    expect(mark?.kind).toBe("point");
    expect(mark && "x" in mark ? mark.x : 0).toBeCloseTo(40 / 320);

    expect(root?.querySelector(".image-canvas-badge")?.textContent?.trim()).toBe("1");
    expect(root?.querySelector(".image-canvas-popover-input")).toBeTruthy();
    expect(root?.querySelector(".image-canvas-marks circle")).toBeNull();
  });

  it("removes only the selected image", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/a.png");
    addCanvasImage("/workspace/generated/b.png");
    await nextTick();

    const remove = root?.querySelector<HTMLButtonElement>("[data-action='remove']");
    expect(remove?.disabled).toBe(false);
    expect(imageCanvas.doc.nodes).toHaveLength(2);
    remove?.click();
    await nextTick();

    expect(imageCanvas.doc.nodes.map((node) => node.path)).toEqual(["/workspace/generated/a.png"]);
    expect(imageCanvas.selectedId).toBe(imageCanvas.doc.nodes[0]?.id);
    expect(root?.querySelectorAll(".image-canvas-node")).toHaveLength(1);
    expect(root?.querySelector(".image-canvas-rail")).toBeNull();
    expect(remove?.disabled).toBe(false);
  });

  it("opens one fitted picture and keeps the others in the rail", async () => {
    bindImageCanvas("s1");
    addCanvasImage("/workspace/generated/a.png");
    addCanvasImage("/workspace/generated/b.png");
    imageCanvas.doc.view = { x: -800, y: 240, k: 2 };
    mountBoard();
    await nextTick();

    expect(imageCanvas.doc.view).toEqual({ x: 0, y: 0, k: 1 });
    const stage = root?.querySelector(".image-canvas-stage");
    const node = stage?.querySelector<HTMLElement>(".image-canvas-node");
    expect(stage?.querySelectorAll(".image-canvas-node")).toHaveLength(1);
    expect(stage?.querySelector(".image-canvas-thumb")).toBeNull();
    expect(node?.style.transform).toBe("translate(0px, 0px) scale(1)");
    expect(root?.querySelectorAll(".image-canvas-rail .image-canvas-thumb")).toHaveLength(2);
    expect(node?.textContent).toContain("b.png");
  });

  it("switches the stage image from the side rail", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/a.png");
    addCanvasImage("/workspace/generated/b.png");
    await nextTick();

    expect(root?.querySelectorAll(".image-canvas-node")).toHaveLength(1);
    expect(root?.querySelector(".image-canvas-name")?.textContent).toContain("b.png");
    const thumbs = [...(root?.querySelectorAll<HTMLButtonElement>(".image-canvas-thumb") || [])];
    expect(thumbs).toHaveLength(2);
    expect(thumbs[1]?.getAttribute("data-on")).toBe("true");
    thumbs[0]?.click();
    await nextTick();

    expect(imageCanvas.selectedId).toBe(imageCanvas.doc.nodes[0]?.id);
    expect(root?.querySelectorAll(".image-canvas-node")).toHaveLength(1);
    expect(root?.querySelector(".image-canvas-name")?.textContent).toContain("a.png");
    expect(thumbs[0]?.getAttribute("data-on")).toBe("true");
  });

  it("discards a canceled drag instead of committing a mark", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    const node = root?.querySelector<HTMLElement>(".image-canvas-node");
    if (!board || !node) throw new Error("missing canvas");
    box(board, 800, 600);
    box(node, 320, 240, 40, 40);

    root?.querySelector<HTMLButtonElement>("[data-canvas-tool='rect']")?.click();
    node.dispatchEvent(pointer("pointerdown", 80, 80));
    board.dispatchEvent(pointer("pointermove", 180, 160));
    board.dispatchEvent(pointer("pointercancel", 180, 160));
    await nextTick();

    expect(imageCanvas.doc.nodes[0]?.marks).toHaveLength(0);
  });

  it("ignores Backspace outside the canvas and deletes only when focused inside", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    await nextTick();

    const board = root?.querySelector<HTMLElement>(".image-canvas");
    if (!board) throw new Error("missing board");
    Object.defineProperty(board, "offsetParent", { configurable: true, value: document.body });

    const outside = document.createElement("button");
    document.body.appendChild(outside);
    outside.focus();
    outside.dispatchEvent(new KeyboardEvent("keydown", { key: "Backspace", bubbles: true }));
    await nextTick();
    expect(imageCanvas.doc.nodes).toHaveLength(1);

    board.focus();
    board.dispatchEvent(new KeyboardEvent("keydown", { key: "Backspace", bubbles: true }));
    await nextTick();
    expect(imageCanvas.doc.nodes).toHaveLength(0);
    outside.remove();
  });

  it("refits cleanly when switching between images with different aspect ratios", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/wide.png");
    addCanvasImage("/workspace/generated/tall.png");
    await vi.waitUntil(() => Boolean(root?.querySelector(".image-canvas-node img")), { timeout: 1000 });

    const stage = root?.querySelector<HTMLElement>(".image-canvas-stage");
    if (!stage) throw new Error("missing stage");
    Object.defineProperty(stage, "clientWidth", { configurable: true, value: 800 });
    Object.defineProperty(stage, "clientHeight", { configurable: true, value: 600 });

    const tallImg = root?.querySelector<HTMLImageElement>(".image-canvas-node img");
    if (!tallImg) throw new Error("missing tall img");
    Object.defineProperty(tallImg, "complete", { configurable: true, value: true });
    Object.defineProperty(tallImg, "naturalWidth", { configurable: true, value: 500 });
    Object.defineProperty(tallImg, "naturalHeight", { configurable: true, value: 1000 });
    tallImg.dispatchEvent(new Event("load"));
    await nextTick();

    const tallNode = root?.querySelector<HTMLElement>(".image-canvas-node");
    const tallW = parseFloat(tallNode?.style.width || "0");
    const tallH = parseFloat(tallNode?.style.height || "0");
    expect(tallH).toBeGreaterThan(tallW);

    const thumbs = [...(root?.querySelectorAll<HTMLButtonElement>(".image-canvas-thumb") || [])];
    thumbs[0]?.click();
    await nextTick();

    const wideImg = root?.querySelector<HTMLImageElement>(".image-canvas-node img");
    expect(wideImg).not.toBe(tallImg);
    if (!wideImg) throw new Error("missing wide img");
    Object.defineProperty(wideImg, "complete", { configurable: true, value: true });
    Object.defineProperty(wideImg, "naturalWidth", { configurable: true, value: 1000 });
    Object.defineProperty(wideImg, "naturalHeight", { configurable: true, value: 500 });
    wideImg.dispatchEvent(new Event("load"));
    await nextTick();

    const wideNode = root?.querySelector<HTMLElement>(".image-canvas-node");
    const wideW = parseFloat(wideNode?.style.width || "0");
    const wideH = parseFloat(wideNode?.style.height || "0");
    expect(wideW).toBeGreaterThan(wideH);

    thumbs[1]?.click();
    await nextTick();
    await nextTick();
    const backTallNode = root?.querySelector<HTMLElement>(".image-canvas-node");
    expect(parseFloat(backTallNode?.style.height || "0")).toBeGreaterThan(
      parseFloat(backTallNode?.style.width || "0"),
    );
  });

  it("blocks handoff with a clear error when exceeding schema limits", async () => {
    bindImageCanvas("s1");
    mountBoard();
    addCanvasImage("/workspace/generated/demo.png");
    for (let index = 0; index < 33; index += 1) {
      addCanvasMark({ kind: "point", x: 0.1, y: 0.1 });
      const mark = imageCanvas.doc.nodes[0]?.marks[index];
      if (mark) updateCanvasMark(mark.id, `note ${index + 1}`);
    }
    await nextTick();
    root?.querySelector<HTMLButtonElement>("[data-action='handoff']")?.click();
    await nextTick();
    expect(root?.querySelector(".image-canvas-error")?.textContent).toContain("32");
    expect(savedRegionsCalls).toHaveLength(0);
  });
});
