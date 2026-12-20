import { describe, expect, it } from "vitest";
import { sanitizeChatSvg, sanitizeLightboxSvg } from "@/lib/chatUiSvg";

describe("sanitizeChatSvg", () => {
  it("keeps shapes and strips script plus onclick", () => {
    const out = sanitizeChatSvg(
      `<svg viewBox="0 0 680 200" onclick="alert(1)">
        <script>alert(1)</script>
        <rect x="40" y="40" width="80" height="44" fill="#EEF2FE"/>
      </svg>`,
    );
    expect(out).toContain("<rect");
    expect(out).not.toContain("<script>");
    expect(out).not.toContain("onclick=");
  });

  it("wraps a fragment in a 680-wide svg root", () => {
    const out = sanitizeChatSvg(`<circle cx="40" cy="40" r="10" fill="#2F5BEA"/>`);
    expect(out).toContain("<svg");
    expect(out).toContain('viewBox="0 0 680 400"');
    expect(out).toContain("<circle");
  });

  it("strips foreignObject and remote href", () => {
    const out = sanitizeChatSvg(
      `<svg viewBox="0 0 680 200">
        <foreignObject x="0" y="0" width="10" height="10"><p>x</p></foreignObject>
        <a href="https://evil.example">x</a>
      </svg>`,
    );
    expect(out).not.toContain("foreignObject");
    expect(out).not.toContain("https://evil.example");
  });

  it("strips slash-separated onload, SMIL animate, style, and javascript href", () => {
    const out = sanitizeChatSvg(
      `<svg/onload="alert(1)" viewBox="0 0 100 100">
        <style>body { display: none; }</style>
        <animate attributeName="href" to="javascript:alert(1)" onbegin="alert(1)" />
        <a href="javascript:alert(1)"><circle cx="20" cy="20" r="8" fill="#185FA5"/></a>
        <use href="#local-def"/>
      </svg>`,
    );
    expect(out).toContain("<svg");
    expect(out).toContain("<circle");
    expect(out).toContain('href="#local-def"');
    expect(out).not.toMatch(/onload/i);
    expect(out).not.toMatch(/onbegin/i);
    expect(out).not.toContain("<style");
    expect(out).not.toContain("<animate");
    expect(out).not.toMatch(/javascript:/i);
  });

  it("unwraps XML prolog on RDKit SVGs without double-wrapping and keeps dominant-baseline", () => {
    const rdkit = `<?xml version='1.0' encoding='iso-8859-1'?>
      <!-- RDKit 2D drawing -->
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300" width="400px" height="300px">
        <text x="10" y="20" dominant-baseline="central" filter="url(https://evil.example/f.svg#x)">OH</text>
      </svg>`;
    const out = sanitizeChatSvg(rdkit);
    expect(out.match(/<svg\b/gi)?.length).toBe(1);
    expect(out).toContain('viewBox="0 0 400 300"');
    expect(out).not.toContain('viewBox="0 0 680 400"');
    expect(out).toContain('dominant-baseline="central"');
    expect(out).not.toContain("https://evil.example");
  });
});

describe("sanitizeLightboxSvg", () => {
  it("forbids foreignObject by default and permits Mermaid HTML labels only when opted in", () => {
    const diagram = `<svg viewBox="0 0 100 100" onload="alert(1)">
      <script>alert(1)</script>
      <g><foreignObject width="40" height="20"><span>Node A</span></foreignObject></g>
    </svg>`;
    const strict = sanitizeLightboxSvg(diagram);
    expect(strict).not.toMatch(/foreignObject/i);
    expect(strict).not.toMatch(/onload/i);
    expect(strict).not.toContain("<script");

    const mermaid = sanitizeLightboxSvg(diagram, { allowHtmlLabels: true });
    expect(mermaid).toMatch(/<foreignObject/i);
    expect(mermaid).not.toMatch(/onload/i);
    expect(mermaid).not.toContain("<script");
  });
});
