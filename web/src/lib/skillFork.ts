export interface SkillForkOrigin {
  layer: "platform" | "community";
  skillId: string;
  version: string;
}

/** Parse ``public|community/<id>@<version>`` from SKILL.md ``forked_from``. */
export function originFromForkedFrom(value?: string | null): SkillForkOrigin | null {
  const text = (value || "").trim();
  const match = /^(public|community)\/([a-z0-9_-]+)@(.+)$/.exec(text);
  if (!match) return null;
  return {
    layer: match[1] === "community" ? "community" : "platform",
    skillId: match[2],
    version: match[3],
  };
}
