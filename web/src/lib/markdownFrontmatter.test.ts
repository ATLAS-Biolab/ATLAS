import MarkdownIt from "markdown-it";
import { describe, expect, it } from "vitest";
import { previewMarkdownWithFrontmatter, splitMarkdownFrontmatter } from "./markdownFrontmatter";

describe("splitMarkdownFrontmatter", () => {
  it("returns the original text when there is no frontmatter", () => {
    const source = "# Hello\n\nBody.\n";
    expect(splitMarkdownFrontmatter(source)).toEqual({ yaml: null, body: source });
  });

  it("splits a standard SKILL.md header", () => {
    const source = "---\nname: Demo\nversion: 1.0.0\n---\n\n# Demo\n\nDo the work.\n";
    expect(splitMarkdownFrontmatter(source)).toEqual({
      yaml: "name: Demo\nversion: 1.0.0",
      body: "\n# Demo\n\nDo the work.\n",
    });
  });

  it("does not treat an unclosed --- fence as frontmatter", () => {
    const source = "---\nname: Demo\n# still yaml";
    expect(splitMarkdownFrontmatter(source)).toEqual({ yaml: null, body: source });
  });
});

describe("previewMarkdownWithFrontmatter", () => {
  it("wraps YAML so markdown-it will not turn --- into <hr>", () => {
    const source = "---\nname: Demo\n---\n\n# Title\n";
    const preview = previewMarkdownWithFrontmatter(source);
    const md = new MarkdownIt();
    expect(md.render(source)).toContain("<hr");
    expect(md.render(preview)).not.toContain("<hr");
    expect(preview.startsWith("```yaml\n")).toBe(true);
    expect(preview).toContain("name: Demo");
    expect(preview).toContain("# Title");
  });

  it("leaves documents without a header unchanged", () => {
    expect(previewMarkdownWithFrontmatter("# Only body\n")).toBe("# Only body\n");
  });
});
