import { afterEach, describe, expect, it, vi } from "vitest";
import {
  hydrateWorkspaceImages,
  prepareWorkspaceImages,
  resolveMarkdownImageSrc,
  revokeObjectUrls,
  scopedRawFileUrl,
  waitForImages,
} from "@/composables/hydrateWorkspaceImages";
import { renderMarkdown } from "@/composables/useMarkdownRender";

describe("resolveMarkdownImageSrc", () => {
  it("keeps workspace, public, and shared absolute paths", () => {
    expect(
      resolveMarkdownImageSrc("/workspace/sample_project/figures/chart.png"),
    ).toBe("/workspace/sample_project/figures/chart.png");
    expect(resolveMarkdownImageSrc("/shared/reports/figures/a.png")).toBe(
      "/shared/reports/figures/a.png",
    );
    expect(resolveMarkdownImageSrc("/public/logo.png")).toBe("/public/logo.png");
  });

  it("resolves relative paths against the markdown file", () => {
    expect(
      resolveMarkdownImageSrc("figures/chart.png", "/workspace/sample_project/a.md"),
    ).toBe("/workspace/sample_project/figures/chart.png");
  });

  it("skips external and blob urls", () => {
    expect(resolveMarkdownImageSrc("https://cdn.example/a.png")).toBeNull();
    expect(resolveMarkdownImageSrc("blob:http://localhost/1")).toBeNull();
    expect(resolveMarkdownImageSrc("data:image/png;base64,xx")).toBeNull();
  });

  it("blocks /shared markdown from referencing /workspace or /data images", () => {
    expect(resolveMarkdownImageSrc("/workspace/secret.png", "/shared/doc.md")).toBeNull();
    expect(resolveMarkdownImageSrc("/data/secret.png", "/shared/doc.md")).toBeNull();
    expect(resolveMarkdownImageSrc("/shared/../workspace/secret.png", "/shared/doc.md")).toBeNull();
    expect(resolveMarkdownImageSrc("/shared/fig.png", "/shared/doc.md")).toBe("/shared/fig.png");
    expect(resolveMarkdownImageSrc("/public/logo.png", "/shared/doc.md")).toBe("/public/logo.png");
  });
});

describe("scopedRawFileUrl", () => {
  it("includes project scope", () => {
    expect(
      scopedRawFileUrl("/workspace/a.png", { projectId: "proj_1" }),
    ).toBe("/api/filesystem/raw?path=%2Fworkspace%2Fa.png&project_id=proj_1");
  });
});

describe("hydrateWorkspaceImages", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("rewrites workspace img src to signed raw urls", async () => {
    const root = document.createElement("div");
    root.innerHTML =
      '<img src="/workspace/sample_project/figures/chart.png" alt="图4">';
    const signed =
      "/api/filesystem/raw?path=%2Fworkspace%2Fsample_project%2Ffigures%2Fchart.png&project_id=proj_000000000001&access_token=tok";
    const fetchMock = vi.fn(async (input: RequestInfo) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/raw-url?")) {
        return new Response(JSON.stringify({ url: signed, expires_at: 1 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const urls = await hydrateWorkspaceImages(root, {
      authToken: "tok",
      projectId: "proj_000000000001",
    });

    const img = root.querySelector("img")!;
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/filesystem/raw-url?path=%2Fworkspace%2Fsample_project%2Ffigures%2Fchart.png&project_id=proj_000000000001",
      expect.objectContaining({
        headers: { Authorization: "Bearer tok" },
      }),
    );
    expect(img.getAttribute("src")).toBe(signed);
    expect(img.getAttribute("data-atlas-workspace-src")).toBe(
      "/workspace/sample_project/figures/chart.png",
    );
    expect(urls).toEqual([]);
    revokeObjectUrls(urls);
  });

  it("uses data urls for pdf export (self-contained print iframe)", async () => {
    const root = document.createElement("div");
    root.innerHTML = '<img src="/workspace/out/plot.png" alt="p">';
    const blob = new Blob([new Uint8Array([9, 9])], { type: "image/png" });
    vi.stubGlobal("fetch", vi.fn(async () => new Response(blob, { status: 200 })));

    const urls = await hydrateWorkspaceImages(
      root,
      { authToken: "tok", projectId: "proj_1" },
      { asDataUrl: true },
    );

    expect(urls).toEqual([]);
    expect(root.querySelector("img")?.src.startsWith("data:image/png;base64,")).toBe(true);
  });

  it("marks missing images without throwing", async () => {
    const root = document.createElement("div");
    root.innerHTML = '<img src="/workspace/missing.png" alt="x">';
    vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 404 })));

    const urls = await hydrateWorkspaceImages(root, { authToken: "tok" });
    expect(urls).toEqual([]);
    expect(root.querySelector("img")?.classList.contains("md-img-missing")).toBe(true);
  });

  it("uses custom resolveUrl without calling /api/filesystem/raw-url", async () => {
    const root = document.createElement("div");
    root.innerHTML = '<img src="/workspace/fig.png" alt="fig">';
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const resolveUrl = vi.fn(async () => "blob:snapshot/fig-1");

    await hydrateWorkspaceImages(root, {
      authToken: null,
      basePath: "/workspace/report.md",
      resolveUrl,
      sourceKey: "snap:1",
    });

    expect(resolveUrl).toHaveBeenCalledWith("/workspace/fig.png");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(root.querySelector("img")?.getAttribute("src")).toBe("blob:snapshot/fig-1");
  });

  it("waitForImages resolves immediately for already-complete broken images", async () => {
    const root = document.createElement("div");
    const img = document.createElement("img");
    img.setAttribute("src", "https://example.invalid/broken.png");
    Object.defineProperty(img, "complete", { value: true });
    Object.defineProperty(img, "naturalWidth", { value: 0 });
    img.decode = vi.fn(async () => {
      throw new Error("broken");
    });
    root.append(img);

    await expect(waitForImages(root)).resolves.toBeUndefined();
  });

  it("strips same-origin /api/ media URLs in markdown and blocked /shared/ image srcs", () => {
    const html = renderMarkdown(
      '![x](/api/filesystem/raw?path=/data/secret.png) <img src="/foo/../api/filesystem/raw?path=/data/b.png" srcset="/api/filesystem/raw?path=/data/c.png 2x"><video poster="/api/filesystem/raw?path=/data/d.png"></video>',
    );
    expect(html).not.toContain("/api/filesystem/raw");
    expect(html).not.toContain("srcset");
    expect(html).not.toContain("<video");

    const sharedRoot = document.createElement("div");
    sharedRoot.innerHTML = '<img src="/workspace/private.png"><img src="/shared/ok.png">';
    prepareWorkspaceImages(sharedRoot, {
      authToken: "cookie",
      projectId: "p1",
      basePath: "/shared\\doc.md",
    });
    const imgs = sharedRoot.querySelectorAll("img");
    expect(imgs[0].getAttribute("src")).toBeNull();
    expect(imgs[0].classList.contains("md-img-missing")).toBe(true);
    expect(imgs[1].getAttribute("data-atlas-workspace-src")).toBe("/shared/ok.png");
  });
});
