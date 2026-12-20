import { createApp, h, nextTick, ref } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import { patchMarkdownDom } from "@/composables/patchMarkdownDom";
import { clearMintedRawUrls } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

beforeEach(() => {
  clearMintedRawUrls();
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

describe("patchMarkdownDom & streaming Markdown image stability", () => {
  it("preserves the exact live <img> element and avoids aborting mint requests while streaming", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.setSession("cookie", "demo", "csrf", "user", "Demo", null, "u1");

    let mintCalls = 0;
    let releaseMint!: () => void;
    const mintGate = new Promise<void>((resolve) => {
      releaseMint = resolve;
    });
    const futureSec = Math.floor(Date.now() / 1000) + 3600;
    const signedUrl = "/api/filesystem/raw?path=%2Fworkspace%2Fout%2Fmarket.png&token=sig1";

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/raw-url?")) {
        mintCalls += 1;
        await mintGate;
        return new Response(JSON.stringify({ url: signedUrl, expires_at: futureSec }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("", { status: 404 });
    });

    const content = ref("![chart](/workspace/out/market.png)");
    const el = document.createElement("div");
    document.body.appendChild(el);
    root = el;
    app = createApp({
      render: () => h(MarkdownMessage, { content: content.value, sessionId: "web_s1" }),
    });
    app.use(pinia);
    app.mount(el);
    await nextTick();

    const firstImg = el.querySelector<HTMLImageElement>("img")!;
    expect(firstImg).not.toBeNull();
    // Uncached workspace image must not keep raw /workspace/... src (prevents 404 flash).
    expect(firstImg.getAttribute("src")).toBeNull();
    expect(firstImg.getAttribute("data-atlas-workspace-src")).toBe("/workspace/out/market.png");
    expect(mintCalls).toBe(1);

    // Stream text inside the SAME paragraph (single newline -> <br>) while mint is still in flight.
    content.value = "![chart](/workspace/out/market.png)\n分歧的根源";
    await nextTick();
    expect(el.querySelector("img")).toBe(firstImg);
    expect(mintCalls).toBe(1);

    // Complete mint: live <img> receives the signed URL once.
    releaseMint();
    await new Promise((r) => setTimeout(r, 20));
    expect(firstImg.getAttribute("src")).toBe(signedUrl);

    // Stream multiple trailing paragraphs (simulate >32ms cadence): exact <img> node never recreated.
    for (let i = 1; i <= 5; i += 1) {
      content.value += `\n\n第 ${i} 段补充分析。`;
      await new Promise((r) => setTimeout(r, 40));
      await nextTick();
      const currentImg = el.querySelector<HTMLImageElement>("img");
      expect(currentImg).toBe(firstImg);
      expect(currentImg?.getAttribute("src")).toBe(signedUrl);
    }
    expect(mintCalls).toBe(1);
    expect(el.textContent).toContain("第 5 段补充分析");
  });

  it("preserves enhanced .mermaid-frame blocks across streaming updates and resets on theme change", () => {
    const host = document.createElement("div");
    const mmd = '<pre class="mermaid">graph TD\nA--&gt;B</pre>';
    patchMarkdownDom(host, `${mmd}<p>first</p>`);

    // Simulate Mermaid render + enhanceMermaidFrames wrapping <pre> into <div class="mermaid-frame">.
    const pre = host.querySelector("pre.mermaid")!;
    pre.innerHTML = "<svg><text>rendered</text></svg>";
    pre.setAttribute("data-processed", "true");
    const frame = document.createElement("div");
    frame.className = "mermaid-frame";
    host.insertBefore(frame, pre);
    frame.appendChild(pre);

    // Subsequent streaming update appends a second paragraph; rendered frame stays untouched.
    patchMarkdownDom(host, `${mmd}<p>first</p><p>second</p>`);
    expect(host.querySelector(".mermaid-frame")).toBe(frame);
    expect(host.querySelector(".mermaid-frame svg")?.textContent).toBe("rendered");
    expect(host.textContent).toContain("second");

    // Theme toggle requests resetMermaid: frame is replaced with raw <pre class="mermaid">.
    patchMarkdownDom(host, `${mmd}<p>first</p><p>second</p>`, { resetMermaid: true });
    expect(host.querySelector(".mermaid-frame")).toBeNull();
    expect(host.querySelector("pre.mermaid")?.getAttribute("data-processed")).toBeNull();
  });

  it("does not hammer /raw-url on subsequent streaming ticks when mint fails for an image", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.setSession("cookie", "demo", "csrf", "user", "Demo", null, "u1");

    let mintCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).startsWith("/api/filesystem/raw-url?")) {
        mintCalls += 1;
        return new Response("forbidden", { status: 403 });
      }
      return new Response("", { status: 404 });
    });

    const content = ref("![broken](/workspace/out/missing.png)");
    const sessionId = ref<string | null>("web_s1");
    const el = document.createElement("div");
    document.body.appendChild(el);
    root = el;
    app = createApp({
      render: () => h(MarkdownMessage, { content: content.value, sessionId: sessionId.value }),
    });
    app.use(pinia);
    app.mount(el);
    await new Promise((r) => setTimeout(r, 20));
    await nextTick();

    const img = el.querySelector<HTMLImageElement>("img")!;
    expect(img.classList.contains("md-img-missing")).toBe(true);
    expect(mintCalls).toBe(1);

    // Stream several more paragraphs: failed image must NOT trigger retry storm.
    for (let i = 1; i <= 4; i += 1) {
      content.value += `\n\n后续流式段落 ${i}`;
      await new Promise((r) => setTimeout(r, 40));
      await nextTick();
    }
    expect(mintCalls).toBe(1);

    // Scope change resets the failed state and tries once under the new scope.
    sessionId.value = "web_s2";
    await new Promise((r) => setTimeout(r, 40));
    await nextTick();
    expect(mintCalls).toBe(2);
  });

  it("updates container elements when non-class/id attributes change (e.g. table alignment or ol start)", () => {
    const host = document.createElement("div");
    patchMarkdownDom(host, '<table><tbody><tr><td>100</td></tr></tbody></table><ol start="1"><li>a</li></ol>');
    expect(host.querySelector("td")?.getAttribute("style")).toBeNull();
    expect(host.querySelector("ol")?.getAttribute("start")).toBe("1");

    patchMarkdownDom(
      host,
      '<table><tbody><tr><td style="text-align:right">100</td></tr></tbody></table><ol start="3"><li>a</li></ol>',
    );
    expect(host.querySelector("td")?.getAttribute("style")).toBe("text-align:right");
    expect(host.querySelector("ol")?.getAttribute("start")).toBe("3");
  });

  it("re-hydrates images cleanly when scope arrives after initial unhydrated mount", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.setSession("cookie", "demo", "csrf", "user", "Demo", null, "u1");

    const futureSec = Math.floor(Date.now() / 1000) + 3600;
    const signedUrl = "/api/filesystem/raw?path=%2Fworkspace%2Fout%2Fchart.png&token=sig2";
    let mintCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).startsWith("/api/filesystem/raw-url?")) {
        mintCalls += 1;
        return new Response(JSON.stringify({ url: signedUrl, expires_at: futureSec }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("", { status: 404 });
    });

    const sessionId = ref<string | null>(null);
    const el = document.createElement("div");
    document.body.appendChild(el);
    root = el;
    app = createApp({
      render: () =>
        h(MarkdownMessage, {
          content: "![chart](/workspace/out/chart.png)",
          sessionId: sessionId.value,
        }),
    });
    app.use(pinia);
    app.mount(el);
    await nextTick();
    expect(mintCalls).toBe(0);
    expect(el.querySelector("img")?.getAttribute("data-atlas-workspace-src")).toBeNull();

    // Once sessionId arrives, resetImages replaces the unhydrated node and mints signed URL.
    sessionId.value = "web_s9";
    await new Promise((r) => setTimeout(r, 45));
    await nextTick();
    expect(mintCalls).toBe(1);
    expect(el.querySelector("img")?.getAttribute("src")).toBe(signedUrl);
  });

  it("remembers natural image dimensions across remounts to reserve exact aspect-ratio space before load", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.setSession("cookie", "demo", "csrf", "user", "Demo", null, "u1");

    const futureSec = Math.floor(Date.now() / 1000) + 3600;
    const signedUrl = "/api/filesystem/raw?path=%2Fworkspace%2Fout%2Fhero.png&token=sig3";
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).startsWith("/api/filesystem/raw-url?")) {
        return new Response(JSON.stringify({ url: signedUrl, expires_at: futureSec }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("", { status: 404 });
    });

    const el = document.createElement("div");
    document.body.appendChild(el);
    root = el;
    app = createApp({
      render: () =>
        h(MarkdownMessage, {
          content: "![hero](/workspace/out/hero.png)",
          sessionId: "web_dims_1",
        }),
    });
    app.use(pinia);
    app.mount(el);
    await new Promise((r) => setTimeout(r, 20));
    await nextTick();

    // Simulate image finishing load with intrinsic 1200x675 dimensions.
    const firstImg = el.querySelector<HTMLImageElement>("img")!;
    Object.defineProperty(firstImg, "naturalWidth", { value: 1200, configurable: true });
    Object.defineProperty(firstImg, "naturalHeight", { value: 675, configurable: true });
    firstImg.dispatchEvent(new Event("load"));

    // Unmount and remount (simulating page refresh / re-entering session).
    app.unmount();
    app = createApp({
      render: () =>
        h(MarkdownMessage, {
          content: "![hero](/workspace/out/hero.png)",
          sessionId: "web_dims_1",
        }),
    });
    app.use(pinia);
    app.mount(el);
    await nextTick();

    const remountedImg = el.querySelector<HTMLImageElement>("img")!;
    expect(remountedImg.getAttribute("data-atlas-known-dims")).toBe("1");
    expect(remountedImg.style.width).toBe("1200px");
    expect(remountedImg.style.aspectRatio).toBe("1200 / 675");

    // Once loaded again (even if overwritten on disk), temporary placeholder styles clear.
    Object.defineProperty(remountedImg, "naturalWidth", { value: 800, configurable: true });
    Object.defineProperty(remountedImg, "naturalHeight", { value: 800, configurable: true });
    remountedImg.dispatchEvent(new Event("load"));
    expect(remountedImg.getAttribute("data-atlas-known-dims")).toBeNull();
    expect(remountedImg.style.width).toBe("");
    expect(remountedImg.style.aspectRatio).toBe("");
  });
});
