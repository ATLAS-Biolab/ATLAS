// @vitest-environment-options {"settings": {"enableIframePageLoading": true}}
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildPrintDocumentHtml,
  collectKatexCss,
  downloadMarkdownAsPdf,
  pdfTitleFrom,
  PRINT_CSS,
} from "@/lib/markdownPdf";

describe("pdfTitleFrom", () => {
  it("strips markdown and pdf extensions cleanly", () => {
    expect(pdfTitleFrom("GSE300210-report.md")).toBe("GSE300210-report");
    expect(pdfTitleFrom("notes.markdown")).toBe("notes");
    expect(pdfTitleFrom("summary.MDX")).toBe("summary");
    expect(pdfTitleFrom("already.pdf")).toBe("already");
    expect(pdfTitleFrom("   ")).toBe("document");
  });
});

describe("buildPrintDocumentHtml", () => {
  it("embeds print pagination rules, escaped title, and optional KaTeX CSS", () => {
    const html = buildPrintDocumentHtml({
      title: 'Report <A & "B">',
      bodyHtml: "<h1>Title</h1><p>内容</p>",
      katexCss: ".katex { font: normal 1.21em KaTeX_Main; }",
      baseHref: "https://atlas.local/app/",
    });

    expect(html).toContain("<title>Report &lt;A &amp; &quot;B&quot;&gt;</title>");
    expect(html).toContain('<base href="https://atlas.local/app/">');
    expect(html).toContain(".katex { font: normal 1.21em KaTeX_Main; }");
    expect(html).toContain("@page");
    expect(html).toContain("break-inside: avoid");
    expect(html).toContain("display: table-header-group");
    expect(html).toContain('<article class="atlas-md-pdf-root markdown-body"><h1>Title</h1><p>内容</p></article>');
  });

  it("defines anti-slicing rules for headings, images, tables, code, and math", () => {
    expect(PRINT_CSS).toContain("break-after: avoid");
    expect(PRINT_CSS).toContain("max-height: 230mm");
    expect(PRINT_CSS).toContain("orphans: 3");
    expect(PRINT_CSS).toContain("widows: 3");
  });
});

describe("collectKatexCss", () => {
  const injected: HTMLStyleElement[] = [];

  afterEach(() => {
    for (const el of injected.splice(0)) el.remove();
  });

  it("extracts KaTeX rules while excluding unrelated SPA styles", () => {
    const style = document.createElement("style");
    style.textContent = [
      ".app-dark-shell { background: #111; color: #eee; }",
      '@font-face { font-family: "KaTeX_Main"; src: url("fonts/KaTeX_Main-Regular.woff2"); }',
      ".katex-display { display: block; margin: 1em 0; }",
    ].join("\n");
    document.head.append(style);
    injected.push(style);

    const css = collectKatexCss();
    expect(css).toContain("KaTeX_Main");
    expect(css).toContain(".katex-display");
    expect(css).not.toContain(".app-dark-shell");
  });
});

describe("downloadMarkdownAsPdf", () => {
  const originalTitle = "ATLAS Workspace";

  beforeEach(() => {
    document.title = originalTitle;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    // Trigger afterprint to ensure any lingering print frame is cleaned up.
    window.dispatchEvent(new Event("afterprint"));
    document.querySelectorAll("iframe[data-atlas-pdf-frame]").forEach((el) => el.remove());
    document.title = originalTitle;
  });

  it("rejects blank markdown content", async () => {
    await expect(
      downloadMarkdownAsPdf({ filename: "empty.md", content: "   \n  " }),
    ).rejects.toThrow();
  });

  it("renders vector HTML into an isolated print iframe, hydrates workspace images, prints, and cleans up on afterprint", async () => {
    const pngBytes = new Uint8Array([137, 80, 78, 71]);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(new Blob([pngBytes], { type: "image/png" }), { status: 200 })),
    );

    const printCalls: string[] = [];
    const spyOnBodyAppend = vi.spyOn(document.body, "append");
    spyOnBodyAppend.mockImplementation((...nodes: (Node | string)[]) => {
      const result = Element.prototype.append.apply(document.body, nodes);
      for (const node of nodes) {
        if (node instanceof HTMLIFrameElement && node.hasAttribute("data-atlas-pdf-frame")) {
          const win = node.contentWindow;
          const doc = node.contentDocument;
          if (win) {
            win.focus = vi.fn();
            win.print = vi.fn(() => {
              printCalls.push(document.title);
            });
          }
          if (doc) {
            const origClose = doc.close.bind(doc);
            doc.close = () => {
              origClose();
              // happy-dom does not auto-decode data: URLs or fire img load events.
              queueMicrotask(() => {
                for (const img of Array.from(doc.querySelectorAll("img"))) {
                  img.dispatchEvent(new Event("load"));
                }
              });
            };
          }
        }
      }
      return result;
    });

    await downloadMarkdownAsPdf({
      filename: "ATLAS-转录组分析-GSE300210.md",
      content: [
        "# 转录组差异分析报告",
        "",
        "关键指标：$\\log_2\\text{FC} > 0.425$",
        "",
        "| 基因 | log2FC | padj |",
        "| --- | --- | --- |",
        "| CCNB1 | +1.18 | 1.9e-100 |",
        "",
        "![火山图](figures/volcano.png)",
      ].join("\n"),
      projectId: "proj_1",
      basePath: "/workspace/gse300210/report.md",
      authToken: "tok_test",
    });

    expect(printCalls).toEqual(["ATLAS-转录组分析-GSE300210"]);

    const frame = document.querySelector<HTMLIFrameElement>("iframe[data-atlas-pdf-frame]");
    expect(frame).not.toBeNull();
    expect(frame!.style.display).not.toBe("none");

    const frameDoc = frame!.contentDocument!;
    expect(frameDoc.title).toBe("ATLAS-转录组分析-GSE300210");
    expect(frameDoc.body.textContent).toContain("转录组差异分析报告");
    expect(frameDoc.body.textContent).toContain("CCNB1");
    expect(frameDoc.querySelector(".katex")).not.toBeNull();
    const img = frameDoc.querySelector("img");
    expect(img?.getAttribute("src")?.startsWith("data:image/png;base64,")).toBe(true);

    // Loading overlay must already be gone when print preview opens.
    expect(document.querySelectorAll("div").length).toBe(0);

    // Firing afterprint restores document.title and removes the print frame.
    frame!.contentWindow!.dispatchEvent(new Event("afterprint"));
    expect(document.title).toBe(originalTitle);
    expect(document.querySelector("iframe[data-atlas-pdf-frame]")).toBeNull();
  });

  it("restores original title cleanly across consecutive exports and when print() throws", async () => {
    const spyOnBodyAppend = vi.spyOn(document.body, "append");
    let shouldThrow = false;
    spyOnBodyAppend.mockImplementation((...nodes: (Node | string)[]) => {
      const result = Element.prototype.append.apply(document.body, nodes);
      for (const node of nodes) {
        if (node instanceof HTMLIFrameElement && node.hasAttribute("data-atlas-pdf-frame")) {
          const win = node.contentWindow;
          if (win) {
            win.focus = vi.fn();
            win.print = vi.fn(() => {
              if (shouldThrow) throw new Error("print blocked");
            });
          }
        }
      }
      return result;
    });

    // First export without firing afterprint yet.
    await downloadMarkdownAsPdf({ filename: "first.md", content: "# First" });
    expect(document.title).toBe("first");
    expect(document.querySelectorAll("iframe[data-atlas-pdf-frame]").length).toBe(1);

    // Second export cleans up first frame and preserves true originalTitle when done.
    await downloadMarkdownAsPdf({ filename: "second.md", content: "# Second" });
    expect(document.title).toBe("second");
    expect(document.querySelectorAll("iframe[data-atlas-pdf-frame]").length).toBe(1);

    window.dispatchEvent(new Event("afterprint"));
    expect(document.title).toBe(originalTitle);
    expect(document.querySelectorAll("iframe[data-atlas-pdf-frame]").length).toBe(0);

    // Throwing inside print() must immediately restore title and remove frame.
    shouldThrow = true;
    await expect(
      downloadMarkdownAsPdf({ filename: "boom.md", content: "# Boom" }),
    ).rejects.toThrow("print blocked");
    expect(document.title).toBe(originalTitle);
    expect(document.querySelectorAll("iframe[data-atlas-pdf-frame]").length).toBe(0);
  });
});
