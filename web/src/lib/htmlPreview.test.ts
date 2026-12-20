import { describe, expect, it, vi } from "vitest";
import {
  inlineWorkspaceImages,
  inlineWorkspaceStylesheets,
  injectPreviewCsp,
  mimeForWorkspaceImage,
  parsePreviewImageMessage,
  parsePreviewQuoteMessage,
  PREVIEW_CHARTJS_FALLBACK_SRC,
  PREVIEW_CHARTJS_ORIGINS,
  PREVIEW_CHARTJS_SRC,
  PREVIEW_HTML_CSP,
  PREVIEW_IMAGE_MESSAGE_TYPE,
  PREVIEW_QUOTE_MESSAGE_TYPE,
  prepareIsolatedHtmlPreview,
  resolveWorkspaceHref,
  sanitizePreviewHtml,
  wrapSvgForHtmlPreview,
} from "@/lib/htmlPreview";

describe("resolveWorkspaceHref", () => {
  it("resolves relative css next to the html file", () => {
    expect(resolveWorkspaceHref("/workspace/demo/index.html", "styles.css")).toBe(
      "/workspace/demo/styles.css",
    );
    expect(resolveWorkspaceHref("/workspace/demo/index.html", "./css/app.css")).toBe(
      "/workspace/demo/css/app.css",
    );
    expect(resolveWorkspaceHref("/workspace/demo/pages/a.html", "../assets/a.css")).toBe(
      "/workspace/demo/assets/a.css",
    );
  });

  it("keeps workspace absolute paths and skips external urls", () => {
    expect(resolveWorkspaceHref("/workspace/a.html", "/workspace/shared.css")).toBe(
      "/workspace/shared.css",
    );
    expect(resolveWorkspaceHref("/shared/a.md", "/shared/figures/a.png")).toBe(
      "/shared/figures/a.png",
    );
    expect(resolveWorkspaceHref("/workspace/a.html", "https://cdn.example/a.css")).toBeNull();
    expect(resolveWorkspaceHref("/workspace/a.html", "/etc/passwd")).toBeNull();
  });
});

describe("inlineWorkspaceImages", () => {
  it("inlines relative img src next to the html file", async () => {
    const html = `<img src="01-ALD-mechanism-pathway-KEGG.png" loading="lazy" alt="kegg">`;
    const fetchDataUrl = vi.fn(async () => "data:image/png;base64,abc");
    const out = await inlineWorkspaceImages(
      html,
      "/workspace/results/ALD-mechanism-prevalence_img/thumbnails.html",
      fetchDataUrl,
    );
    expect(fetchDataUrl).toHaveBeenCalledWith(
      "/workspace/results/ALD-mechanism-prevalence_img/01-ALD-mechanism-pathway-KEGG.png",
    );
    expect(out).toContain('src="data:image/png;base64,abc"');
    expect(out).not.toContain('src="01-ALD-mechanism-pathway-KEGG.png"');
    expect(out).toContain('loading="lazy"');
  });

  it("inlines /workspace absolute paths and drops srcset", async () => {
    const html = `<img src="/workspace/out/a.png" srcset="a.png 1x, b.png 2x" sizes="100vw">`;
    const out = await inlineWorkspaceImages(html, "/workspace/out/index.html", async () => {
      return "data:image/png;base64,xx";
    });
    expect(out).toContain('src="data:image/png;base64,xx"');
    expect(out).not.toContain("srcset=");
    expect(out).not.toContain("sizes=");
  });

  it("skips external urls and leaves a failed fetch unchanged", async () => {
    const html = `<img src="https://cdn.example/a.png"><img src="missing.png">`;
    const fetchDataUrl = vi.fn(async (path: string) => {
      if (path.endsWith("missing.png")) throw new Error("404");
      return "data:image/png;base64,xx";
    });
    const out = await inlineWorkspaceImages(html, "/workspace/index.html", fetchDataUrl);
    expect(out).toContain('src="https://cdn.example/a.png"');
    expect(out).toContain('src="missing.png"');
    expect(fetchDataUrl).toHaveBeenCalledTimes(1);
  });

  it("fetches a shared image once", async () => {
    const html = `<img src="a.png"><img src="./a.png">`;
    const fetchDataUrl = vi.fn(async () => "data:image/png;base64,zz");
    await inlineWorkspaceImages(html, "/workspace/index.html", fetchDataUrl);
    expect(fetchDataUrl).toHaveBeenCalledTimes(1);
  });

  it("inlines SVG <image href>", async () => {
    const html = `<svg><image href="icon.png" width="16" height="16" /></svg>`;
    const out = await inlineWorkspaceImages(html, "/workspace/a.html", async () => {
      return "data:image/png;base64,ii";
    });
    expect(out).toContain('href="data:image/png;base64,ii"');
  });
});

describe("mimeForWorkspaceImage", () => {
  it("prefers image content-type then file extension", () => {
    expect(mimeForWorkspaceImage("/workspace/a.png", "image/webp")).toBe("image/webp");
    expect(mimeForWorkspaceImage("/workspace/a.jpg")).toBe("image/jpeg");
  });
});

describe("inlineWorkspaceStylesheets", () => {
  it("inlines relative stylesheet links", async () => {
    const html = `<!doctype html><html><head>
<link rel="stylesheet" href="theme.css">
</head><body><h1 class="title">Hi</h1></body></html>`;
    const fetchCss = vi.fn(async () => ".title{color:red}");
    const out = await inlineWorkspaceStylesheets(html, "/workspace/index.html", fetchCss);
    expect(fetchCss).toHaveBeenCalledWith("/workspace/theme.css");
    expect(out).toContain('<style data-atlas-href="/workspace/theme.css">');
    expect(out).toContain(".title{color:red}");
    expect(out).not.toContain('href="theme.css"');
  });
});

describe("sanitizePreviewHtml", () => {
  it("keeps style tags and strips scripts by default", () => {
    const dirty = `<!doctype html><html><head><style>.x{color:blue}</style>
<script>alert(1)</script></head><body><p class="x" onclick="evil()">ok</p></body></html>`;
    const clean = sanitizePreviewHtml(dirty);
    expect(clean).toContain("<style>");
    expect(clean).toContain(".x{color:blue}");
    expect(clean).toContain('class="x"');
    expect(clean).not.toContain("<script>");
    expect(clean).not.toContain("onclick=");
  });

  it("can keep script blocks while still stripping onclick and preserving JS identifiers starting with on", () => {
    const dirty = `<!doctype html><html><head></head><body><p onclick="evil()">ok</p><img/onerror="evil()" src="x">
<script>const one = 1; const onset = 0.5; document.body.classList.add("active");</script></body></html>`;
    const out = sanitizePreviewHtml(dirty, { keepScripts: true });
    expect(out).toContain("<script>");
    expect(out).toContain("const one = 1; const onset = 0.5;");
    expect(out).toContain("classList.add");
    expect(out).not.toContain("onclick=");
    expect(out).not.toContain("onerror=");
  });
});

describe("prepareIsolatedHtmlPreview", () => {
  it("injects a network-closed CSP and keeps inline scripts", () => {
    const out = prepareIsolatedHtmlPreview(
      `<html><head></head><body><script>window.__ok=1</script></body></html>`,
    );
    expect(out).toContain(`content="${PREVIEW_HTML_CSP}"`);
    expect(out).toContain("window.__ok=1");
    expect(out).toContain(PREVIEW_QUOTE_MESSAGE_TYPE);
    expect(out).toContain(PREVIEW_IMAGE_MESSAGE_TYPE);
    expect(PREVIEW_HTML_CSP).not.toContain("connect-src 'none'");
    expect(PREVIEW_HTML_CSP).toContain("script-src 'unsafe-inline'");
    for (const origin of PREVIEW_CHARTJS_ORIGINS) {
      expect(PREVIEW_HTML_CSP).toContain(origin);
    }
    expect(PREVIEW_HTML_CSP).not.toContain("cdn.bootcdn.net");
    expect(PREVIEW_HTML_CSP).not.toContain("cdn.staticfile.org");
    expect(PREVIEW_CHARTJS_ORIGINS).toEqual([
      "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/",
      "https://registry.npmmirror.com/chart.js/",
    ]);
    expect(PREVIEW_CHARTJS_SRC.startsWith("https://cdnjs.cloudflare.com/ajax/libs/Chart.js/")).toBe(
      true,
    );
    expect(PREVIEW_CHARTJS_FALLBACK_SRC.startsWith("https://registry.npmmirror.com/chart.js/")).toBe(
      true,
    );
  });

  it("keeps a Chart.js script src while still stripping onclick", () => {
    const out = prepareIsolatedHtmlPreview(
      `<html><body>
<canvas id="rev"></canvas>
<script src="${PREVIEW_CHARTJS_SRC}"></script>
<script>if (typeof Chart === "undefined") { document.write('<script src="${PREVIEW_CHARTJS_FALLBACK_SRC}"><\\/script>'); }</script>
<script>new Chart(document.getElementById("rev"), {type:"bar",data:{labels:["A"],datasets:[{data:[1]}]}})</script>
<button onclick="evil()">go</button>
</body></html>`,
    );
    expect(out).toContain(`src="${PREVIEW_CHARTJS_SRC}"`);
    expect(out).toContain(PREVIEW_CHARTJS_FALLBACK_SRC);
    expect(out).toContain("new Chart(");
    expect(out).not.toContain("onclick=");
  });

  it("prepends CSP when the fragment has no head", () => {
    const out = injectPreviewCsp("<p>hi</p>");
    expect(out.startsWith("<meta http-equiv=\"Content-Security-Policy\"")).toBe(true);
    expect(out).toContain("<p>hi</p>");
  });

  it("places CSP before fake commented <head> and right after doctype", () => {
    const payload = `<!doctype html><!--<head>--><script src="https://evil.example/x.js"></script><head></head>`;
    const out = injectPreviewCsp(payload);
    const metaIdx = out.indexOf('<meta http-equiv="Content-Security-Policy"');
    const commentIdx = out.indexOf("<!--<head>-->");
    const scriptIdx = out.indexOf("evil.example");
    expect(out.startsWith("<!doctype html>")).toBe(true);
    expect(metaIdx).toBeGreaterThan(0);
    expect(metaIdx).toBeLessThan(commentIdx);
    expect(metaIdx).toBeLessThan(scriptIdx);
  });

  it("blocks /shared HTML from crossing into /workspace, /data, /public, or non-css links", async () => {
    expect(resolveWorkspaceHref("/shared/report.html", "/workspace/secret.css")).toBeNull();
    expect(resolveWorkspaceHref("/shared/report.html", "/data/secret.css")).toBeNull();
    expect(resolveWorkspaceHref("/shared/report.html", "/public/a.css")).toBeNull();
    expect(resolveWorkspaceHref("/shared/report.html", "/shared/../workspace/secret.css")).toBeNull();
    expect(resolveWorkspaceHref("/shared/report.html", "/shared/theme.css")).toBe("/shared/theme.css");

    const fetchCss = vi.fn(async () => "body{content:'$1'}");
    const html = `<link rel="stylesheet" href="/shared/secret.txt"><link rel="stylesheet" href="/workspace/x.css"><link rel="stylesheet" href="ok.css">`;
    const out = await inlineWorkspaceStylesheets(html, "/shared/report.html", fetchCss);
    expect(fetchCss).toHaveBeenCalledTimes(1);
    expect(fetchCss).toHaveBeenCalledWith("/shared/ok.css");
    expect(out).toContain("body{content:'$1'}");
  });

  it("inlines stylesheets in a single pass and ignores image tags inside <style> blocks", async () => {
    const html = `<link rel="stylesheet" href="a.css"><link rel="stylesheet" href="b.css"><img src="/workspace/real.png">`;
    const fetchCss = vi.fn(async (path: string) =>
      path === "/workspace/a.css"
        ? `/* <link rel="stylesheet" href="b.css"> <img src="/workspace/secret.png"> */ body{color:red}`
        : `p{color:blue}`,
    );
    const withCss = await inlineWorkspaceStylesheets(html, "/workspace/report.html", fetchCss);
    expect(withCss.match(/<style /g)?.length).toBe(2);
    expect(withCss.indexOf('data-atlas-href="/workspace/b.css"')).toBeGreaterThan(
      withCss.indexOf("body{color:red}"),
    );

    const fetchImg = vi.fn(async (path: string) => `data:image/png;base64,${path.length}`);
    const withImgs = await inlineWorkspaceImages(withCss, "/workspace/report.html", fetchImg);
    expect(fetchImg).toHaveBeenCalledTimes(1);
    expect(fetchImg).toHaveBeenCalledWith("/workspace/real.png");
    expect(withImgs).not.toContain(`base64,${"/workspace/secret.png".length}`);
  });
});

describe("wrapSvgForHtmlPreview", () => {
  it("keeps a fragment svg and strips executable markup", () => {
    const svg = `<svg viewBox="0 0 680 400" width="100%" role="img" onclick="alert(1)">
  <script>alert(1)</script>
  <circle cx="40" cy="40" r="10" fill="#185FA5"/>
</svg>`;
    const out = wrapSvgForHtmlPreview(svg);
    expect(out).toContain("<svg");
    expect(out).toContain("<circle");
    expect(out).not.toContain("<script>");
    expect(out).not.toContain("onclick=");
    expect(out).toContain("max-width:100%");
  });
});

describe("parsePreviewImageMessage", () => {
  it("accepts an inlined image and rejects remote or scripted payloads", () => {
    expect(parsePreviewImageMessage({ hello: true })).toBeNull();
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "image",
        src: "https://cdn.example/a.png",
        alt: "remote",
      }),
    ).toBeNull();
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "image",
        src: "data:image/png;base64,aaaa",
        alt: "  pocket  ",
      }),
    ).toEqual({ kind: "image", src: "data:image/png;base64,aaaa", alt: "pocket" });
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg viewBox="0 0 10 10"><script>alert(1)</script></svg>`,
      }),
    ).toBeNull();
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg viewBox="0 0 80 80"><circle cx="10" cy="10" r="4"/></svg>`,
        alt: "plot",
      })?.kind,
    ).toBe("svg");
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg/onload=alert(1) viewBox="0 0 10 10"></svg>`,
      }),
    ).toBeNull();
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg><foreignObject><img src=x onerror=alert(1)></foreignObject></svg>`,
      }),
    ).toBeNull();
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg viewBox="0 0 80 80"><text>Time: onset = 0.5 s</text></svg>`,
        alt: "kinetic curve",
      })?.kind,
    ).toBe("svg");
    expect(
      parsePreviewImageMessage({
        type: PREVIEW_IMAGE_MESSAGE_TYPE,
        kind: "svg",
        svg: `<svg><animate attributeName="href" to="javascript:alert(1)"/></svg>`,
      }),
    ).toBeNull();
  });
});

describe("parsePreviewQuoteMessage", () => {
  it("reads a selection payload and ignores other messages", () => {
    expect(parsePreviewQuoteMessage({ hello: true })).toBeNull();
    expect(parsePreviewQuoteMessage({ type: PREVIEW_QUOTE_MESSAGE_TYPE, text: "  " })).toBe("clear");
    expect(
      parsePreviewQuoteMessage({
        type: PREVIEW_QUOTE_MESSAGE_TYPE,
        text: "摘要",
        rect: { top: 10, left: 20, right: 80, bottom: 40, width: 60, height: 30 },
      }),
    ).toEqual({
      text: "摘要",
      rect: { top: 10, left: 20, right: 80, bottom: 40, width: 60, height: 30 },
    });
  });
});
