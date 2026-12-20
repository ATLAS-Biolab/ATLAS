import { describe, expect, it, afterEach } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import type { SkillItem } from "@/composables/useSkills";
import { sortSkillCatalog } from "./skillCatalogSort";

function skill(partial: Partial<SkillItem> & Pick<SkillItem, "skill_id">): SkillItem {
  return {
    name: partial.skill_id,
    description: "",
    version: "1.0.0",
    priority: 0,
    forked_from: null,
    layer: "platform",
    tags: [],
    ...partial,
  };
}

describe("sortSkillCatalog", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("orders by copy_count descending and uses name as a tiebreaker", () => {
    setLocalePreference("en-US");
    const items = [
      skill({ skill_id: "beta", name: "Beta", copy_count: 2 }),
      skill({ skill_id: "alpha", name: "Alpha", copy_count: 2 }),
      skill({ skill_id: "gamma", name: "Gamma", copy_count: 9 }),
    ];
    expect(sortSkillCatalog(items, "copy_count").map((item) => item.skill_id)).toEqual([
      "gamma",
      "alpha",
      "beta",
    ]);
  });

  it("orders by updated_at, falling back to last_used_at", () => {
    const items = [
      skill({ skill_id: "old", updated_at: "2026-01-01T00:00:00Z" }),
      skill({ skill_id: "used", last_used_at: "2026-08-01T00:00:00Z" }),
      skill({ skill_id: "new", updated_at: "2026-09-01T00:00:00Z" }),
    ];
    expect(sortSkillCatalog(items, "updated_at").map((item) => item.skill_id)).toEqual([
      "new",
      "used",
      "old",
    ]);
  });
});
