import { describe, expect, it } from "vitest";
import { renderMarkdown } from "./useMarkdownRender";

describe("GFM task lists", () => {
  it("renders checked and unchecked items as disabled checkboxes", () => {
    const html = renderMarkdown("- [x] done\n- [ ] todo");
    expect(html).toContain('class="task-list-item"');
    expect(html).toContain('class="task-list-item-checkbox"');
    expect(html).toContain('type="checkbox"');
    expect(html).toContain("checked");
    expect(html).toContain("disabled");
    expect(html).toContain("done");
    expect(html).toContain("todo");
  });

  it("strips style and foreignObject tags while preserving KaTeX and code copy buttons", () => {
    const html = renderMarkdown(
      `<style>body { display: none; }</style>\n` +
        `<svg><foreignObject><div>spoof</div></foreignObject></svg>\n\n` +
        `Inline math $E = mc^2$ and code:\n\n\`\`\`python\nprint(1)\n\`\`\``,
    );
    expect(html).not.toContain("<style");
    expect(html).not.toContain("display: none");
    expect(html).not.toMatch(/<foreignObject/i);
    expect(html).toContain("katex");
    expect(html).toContain("code-copy");
  });
});
