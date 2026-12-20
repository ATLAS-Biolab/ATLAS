import { describe, expect, it } from "vitest";
import { renderMarkdown } from "./useMarkdownRender";

/**
 * A rendered <a> is a promise that clicking goes somewhere. Anything that cannot
 * navigate must render as text instead of advertising a click.
 */
describe("fenced code language label", () => {
  it("shows a chip for fences that declare a language", () => {
    const html = renderMarkdown("```yaml\nid: x\n```");
    expect(html).toContain('class="code-lang"');
    expect(html).toContain(">yaml<");
  });

  it("does not invent a text badge for unlabeled fences", () => {
    const html = renderMarkdown("```\nplain\n```");
    expect(html).not.toContain('class="code-lang"');
    expect(html).toContain("code-block-head--no-lang");
    expect(html).toContain("code-scroll-body");
    expect(html).toContain("code-copy");
    expect(html).toContain('href="#i-copy"');
    expect(html).toContain('href="#i-check"');
  });

  it("hides language chip when codeLanguageLabel is false", () => {
    const html = renderMarkdown("```yaml\nid: x\n```", { codeLanguageLabel: false });
    expect(html).not.toContain('class="code-lang"');
    expect(html).toContain("code-block-head--no-lang");
  });
});
describe("link affordance", () => {
  it("does not autolink bare domain mentions", () => {
    const html = renderMarkdown("ClinicalTrials.gov: 通过 web_search 补充检索");
    expect(html).not.toContain("<a ");
    expect(html).toContain("ClinicalTrials.gov");
  });

  it("does not autolink bare emails", () => {
    const html = renderMarkdown("联系 foo@bar.com");
    expect(html).not.toContain("mailto:");
  });

  it("autolinks urls written with a scheme", () => {
    const html = renderMarkdown("见 https://pubmed.ncbi.nlm.nih.gov/39412509/");
    expect(html).toContain(
      '<a href="https://pubmed.ncbi.nlm.nih.gov/39412509/" target="_blank"',
    );
  });

  it("stops an autolinked url at CJK punctuation", () => {
    const html = renderMarkdown("见 https://example.com/a。下一句");
    expect(html).toContain('href="https://example.com/a"');
    expect(html).toContain("。下一句");
    expect(html).not.toContain("%E3%80%82");
  });

  it("stops an autolinked url at a fullwidth closing paren", () => {
    const html = renderMarkdown("（https://example.com/a）后续");
    expect(html).toContain('href="https://example.com/a"');
    expect(html).toContain("）后续");
  });

  it("degrades relative links to plain text", () => {
    const html = renderMarkdown("见 [报告](./report.md)");
    expect(html).not.toContain("<a ");
    expect(html).toContain('<span class="md-plain-link">报告</span>');
  });

  it("degrades anchors that name no heading", () => {
    const html = renderMarkdown("见 [第三节](#三-证据分级)");
    expect(html).not.toContain("<a ");
    expect(html).toContain("第三节");
  });

  it("links a table of contents to its headings", () => {
    const html = renderMarkdown(
      [
        "## 目录",
        "",
        "1. [核心通路与机制骨架](#1-核心通路与机制骨架)",
        "2. [Top 15 优先级排序与理由](#2-top-15-优先级排序与理由)",
        "",
        "## 1. 核心通路与机制骨架",
        "",
        "## 2. Top 15 优先级排序与理由",
      ].join("\n"),
    );
    expect(html).toContain('<h2 id="1-核心通路与机制骨架">');
    expect(html).toContain('<h2 id="2-top-15-优先级排序与理由">');
    expect(html).toContain('class="md-anchor-link"');
    // Same-document jumps must not open a new tab.
    expect(html).not.toContain('target="_blank" rel="noopener noreferrer">核心通路');
  });

  // happy-dom unwraps the first top-level element of a sanitized fragment, so keep a
  // leading paragraph in fixtures that assert on heading markup.
  it("gives duplicate headings distinct ids", () => {
    const html = renderMarkdown("前言\n\n## 结论\n\n## 结论");
    expect(html).toContain('<h2 id="结论">');
    expect(html).toContain('<h2 id="结论-1">');
  });

  it("keeps heading anchors working in the preview pane", () => {
    const html = renderMarkdown("- [跳转](#结论)\n\n## 结论", { filePathChips: false });
    expect(html).toContain('<h2 id="结论">');
    expect(html).toContain('class="md-anchor-link"');
  });

  it("degrades empty hrefs to plain text", () => {
    const html = renderMarkdown("见 [报告]()");
    expect(html).not.toContain("<a ");
    expect(html).toContain("报告");
  });

  it("degrades non-navigable schemes to plain text", () => {
    const html = renderMarkdown("[打开](ftp://example.com/x)");
    expect(html).not.toContain("<a ");
    expect(html).toContain("打开");
  });

  it("keeps explicit mailto links clickable", () => {
    const html = renderMarkdown("[写信](mailto:foo@bar.com)");
    expect(html).toContain('<a href="mailto:foo@bar.com" target="_blank"');
  });
});
