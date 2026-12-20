import { createApp, h } from "vue";
import { describe, expect, it } from "vitest";
import AtlasIcon, { FILLED_ICONS } from "./AtlasIcon.vue";
import spriteSource from "./IconSprite.vue?raw";

const sourceFiles = import.meta.glob<string>(
  ["/src/**/*.{vue,ts}", "!/src/**/*.test.ts"],
  { query: "?raw", import: "default", eager: true },
);

function parseSpriteSymbols(raw: string): Map<string, { viewBox: string; body: string }> {
  const map = new Map<string, { viewBox: string; body: string }>();
  const re = /<symbol\s+id="([^"]+)"\s+viewBox="([^"]+)"[^>]*>([\s\S]*?)<\/symbol>/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(raw)) !== null) {
    map.set(match[1], { viewBox: match[2], body: match[3] });
  }
  return map;
}

describe("AtlasIcon native sprite system", () => {
  it("renders stroke and filled sprite icons across all 4 even-pixel size tiers", () => {
    const root = document.createElement("div");
    const app = createApp({
      render: () =>
        h("div", [
          h(AtlasIcon, { name: "i-folder", size: "xs" }),
          h(AtlasIcon, { name: "i-bot", size: "sm" }),
          h(AtlasIcon, { name: "i-resource", size: "md" }),
          h(AtlasIcon, { name: "i-chem-draw", size: "lg" }),
        ]),
    });
    app.mount(root);

    const svgs = [...root.querySelectorAll("svg")];
    expect(svgs).toHaveLength(4);

    expect(svgs[0]!.getAttribute("data-icon")).toBe("i-folder");
    expect(svgs[0]!.classList.contains("xs")).toBe(true);
    expect(svgs[0]!.classList.contains("fill")).toBe(false);
    expect(svgs[0]!.querySelector("use")?.getAttribute("href")).toBe("#i-folder");

    expect(svgs[1]!.getAttribute("data-icon")).toBe("i-bot");
    expect(svgs[1]!.classList.contains("sm")).toBe(true);
    expect(svgs[1]!.classList.contains("fill")).toBe(false);

    expect(svgs[2]!.getAttribute("data-icon")).toBe("i-resource");
    expect(svgs[2]!.classList.contains("md")).toBe(false);
    expect(svgs[2]!.classList.contains("fill")).toBe(true);

    expect(svgs[3]!.getAttribute("data-icon")).toBe("i-chem-draw");
    expect(svgs[3]!.classList.contains("lg")).toBe(true);
    expect(svgs[3]!.classList.contains("fill")).toBe(false);

    app.unmount();
  });

  it("keeps every symbol viewBox 1:1 square and syncs FILLED_ICONS with IconSprite.vue", () => {
    const symbols = parseSpriteSymbols(spriteSource);
    expect(symbols.size).toBeGreaterThanOrEqual(90);

    const nonSquare: string[] = [];
    const filledInSprite = new Set<string>();
    for (const [id, { viewBox, body }] of symbols) {
      const parts = viewBox.trim().split(/\s+/).map(Number);
      if (parts.length !== 4 || parts.some(Number.isNaN) || parts[2] !== parts[3]) {
        nonSquare.push(`${id} (${viewBox})`);
      }
      if (/fill="(?:currentColor|#fff)"/.test(body)) {
        filledInSprite.add(id);
      }
    }

    expect(nonSquare).toEqual([]);
    expect([...FILLED_ICONS].sort()).toEqual([...filledInSprite].sort());
  });

  it("maps every i-* icon referenced across web/src to a symbol in IconSprite.vue", () => {
    const symbols = parseSpriteSymbols(spriteSource);
    const entries = Object.entries(sourceFiles);
    expect(entries.length).toBeGreaterThan(50);

    const missing = new Set<string>();
    const iconNameRe = /["'](i-[a-z0-9-]+)["']/g;

    for (const [file, content] of entries) {
      if (file.endsWith("IconSprite.vue")) continue;
      let match: RegExpExecArray | null;
      while ((match = iconNameRe.exec(content)) !== null) {
        if (!symbols.has(match[1])) {
          missing.add(`${match[1]} (${file})`);
        }
      }
    }

    expect([...missing]).toEqual([]);
  });
});
