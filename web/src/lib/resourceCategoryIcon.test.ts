import { describe, expect, it } from "vitest";
import { RESOURCE_CATEGORY_ORDER, isKnownResourceCategory } from "./resourceCategoryIcon";

describe("resource categories", () => {
  it("keeps database categories before compute categories and fallback last", () => {
    expect(RESOURCE_CATEGORY_ORDER.indexOf("pharmacogenomics"))
      .toBeLessThan(RESOURCE_CATEGORY_ORDER.indexOf("folding"));
    expect(RESOURCE_CATEGORY_ORDER.at(-1)).toBe("other");
    expect(new Set(RESOURCE_CATEGORY_ORDER).size).toBe(RESOURCE_CATEGORY_ORDER.length);
  });

  it("recognizes catalog keys and rejects unknown ones", () => {
    expect(isKnownResourceCategory("folding")).toBe(true);
    expect(isKnownResourceCategory("structure_search")).toBe(true);
    expect(isKnownResourceCategory("cheminformatics")).toBe(true);
    expect(isKnownResourceCategory("sequence")).toBe(true);
    expect(isKnownResourceCategory("annotation")).toBe(false);
    expect(isKnownResourceCategory("admet")).toBe(true);
    expect(isKnownResourceCategory("rna_structure")).toBe(true);
    expect(isKnownResourceCategory("nucleic_design")).toBe(true);
    expect(isKnownResourceCategory("unknown")).toBe(false);
  });
});
