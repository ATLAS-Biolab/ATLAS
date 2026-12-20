import type { CommunitySort, SkillItem } from "@/composables/useSkills";
import { compareText } from "@/lib/formatNumber";

export const SKILL_CATALOG_SORTS: CommunitySort[] = [
  "copy_count",
  "star_count",
  "updated_at",
];

function metric(skill: SkillItem, key: "copy_count" | "star_count"): number {
  const value = skill[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function recency(skill: SkillItem): number {
  return Date.parse(skill.updated_at || skill.last_used_at || "") || 0;
}

/** Desc by the selected catalog metric, then by name. */
export function compareSkillCatalog(a: SkillItem, b: SkillItem, sort: CommunitySort): number {
  const diff =
    sort === "updated_at" ? recency(b) - recency(a) : metric(b, sort) - metric(a, sort);
  if (diff !== 0) return diff;
  return compareText(a.name || a.skill_id, b.name || b.skill_id);
}

export function sortSkillCatalog(items: SkillItem[], sort: CommunitySort): SkillItem[] {
  return [...items].sort((a, b) => compareSkillCatalog(a, b, sort));
}
