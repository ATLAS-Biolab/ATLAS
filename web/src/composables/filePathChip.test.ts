import { describe, expect, it } from "vitest";
import {
  isProbablyDirectory,
  parseFilePathRef,
  renderFilePathChip,
} from "@/composables/filePathChip";
import { renderMarkdown } from "@/composables/useMarkdownRender";

describe("filePathChip", () => {
  it("parses workspace path with line", () => {
    expect(parseFilePathRef("/workspace/src/transform.ts:374")).toEqual({
      path: "/workspace/src/transform.ts",
      line: 374,
      name: "transform.ts",
      isDir: false,
    });
  });

  it("parses directory paths with trailing slash", () => {
    expect(parseFilePathRef("/workspace/liver-fibrosis-project/")).toEqual({
      path: "/workspace/liver-fibrosis-project",
      line: undefined,
      name: "liver-fibrosis-project",
      isDir: true,
    });
  });

  it("treats extensionless basenames as directories", () => {
    expect(isProbablyDirectory("/workspace/src")).toBe(true);
    expect(isProbablyDirectory("/workspace/out/plot.png")).toBe(false);
    expect(isProbablyDirectory("/workspace/figures")).toBe(true);
    expect(isProbablyDirectory("/workspace/.fonts")).toBe(true);
    expect(isProbablyDirectory("/workspace/.vscode")).toBe(true);
    expect(isProbablyDirectory("/workspace/.gitignore")).toBe(false);
    expect(isProbablyDirectory("/workspace/Makefile")).toBe(false);
    expect(parseFilePathRef("/workspace/liver-fibrosis-project")?.isDir).toBe(true);
    expect(parseFilePathRef("/workspace/.fonts")?.isDir).toBe(true);
  });

  it("parses #L line anchors and file paths", () => {
    expect(parseFilePathRef("/workspace/a.py#L12")?.line).toBe(12);
    expect(parseFilePathRef("/workspace/out/line_chart.png")).toMatchObject({
      name: "line_chart.png",
      isDir: false,
      line: undefined,
    });
  });

  it("rejects non-workspace paths", () => {
    expect(parseFilePathRef("https://example.com/a.ts")).toBeNull();
    expect(parseFilePathRef("`not-a-path`")).toBeNull();
    expect(parseFilePathRef("/tmp/secret.txt")).toBeNull();
  });

  it("renders chip markup without type icon", () => {
    const html = renderFilePathChip({
      path: "/workspace/src/transform.ts",
      line: 374,
      name: "transform.ts",
      isDir: false,
    });
    expect(html).toContain('class="file-chip"');
    expect(html).toContain('data-path="/workspace/src/transform.ts"');
    expect(html).toContain('data-line="374"');
    expect(html).not.toContain("file-chip-icon");
    expect(html).toContain("transform.ts");
    expect(html).toContain("(line 374)");
  });

  it("marks directory chips with data-dir", () => {
    const html = renderFilePathChip({
      path: "/workspace/liver-fibrosis-project",
      name: "liver-fibrosis-project",
      isDir: true,
    });
    expect(html).toContain('data-dir="1"');
    expect(html).not.toContain("file-chip-icon");
  });
});

describe("renderMarkdown file chips", () => {
  it("turns inline code workspace paths into file chips", () => {
    const html = renderMarkdown("saved to `/workspace/line_chart.png`");
    expect(html).toContain('class="file-chip"');
    expect(html).toContain('data-path="/workspace/line_chart.png"');
    expect(html).toContain("line_chart.png");
    expect(html).not.toContain("PNG");
    expect(html).not.toContain("file-chip-icon");
    expect(html).not.toContain("<code>");
  });

  it("keeps paths plain but external links clickable when chips are off (preview pane)", () => {
    const html = renderMarkdown(
      "see `/workspace/line_chart.png` and [docs](https://example.com)",
      { filePathChips: false },
    );
    expect(html).not.toContain("file-chip");
    // The path stays inert inline code…
    expect(html).toContain("<code>/workspace/line_chart.png</code>");
    // …but a real source link must survive, or citations die in the preview pane.
    expect(html).toContain('<a href="https://example.com" target="_blank"');
  });

  it("turns bare paths and line refs into chips", () => {
    const html = renderMarkdown("相关处理在 /workspace/src/transform.ts:374。");
    expect(html).toContain('data-path="/workspace/src/transform.ts"');
    expect(html).toContain('data-line="374"');
    expect(html).toContain("(line 374)");
  });

  it("keeps directory paths plain (not clickable chips)", () => {
    const html = renderMarkdown(
      "存放在 `/workspace/figures` 与 `/workspace/.fonts/`，文件见 `/workspace/out/plot.png`",
    );
    expect(html).not.toContain('data-path="/workspace/figures"');
    expect(html).not.toContain('data-path="/workspace/.fonts"');
    expect(html).not.toContain('data-dir="1"');
    expect(html).toContain("<code>/workspace/figures</code>");
    expect(html).toContain("<code>/workspace/.fonts/</code>");
    expect(html).toContain('data-path="/workspace/out/plot.png"');
  });

  it("turns workspace markdown links into chips", () => {
    const html = renderMarkdown("see [src](/workspace/src/main.py#L10)");
    expect(html).toContain('data-path="/workspace/src/main.py"');
    expect(html).toContain('data-line="10"');
    expect(html).not.toContain('href="/workspace/src/main.py');
  });

  it("keeps normal inline code unchanged", () => {
    const html = renderMarkdown("use `npm install`");
    expect(html).toContain("<code>");
    expect(html).not.toContain("file-chip");
  });
});
