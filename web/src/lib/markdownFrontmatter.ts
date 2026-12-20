/** Split YAML frontmatter from a SKILL.md (or other) markdown document. */
export function splitMarkdownFrontmatter(source: string): { yaml: string | null; body: string } {
  const text = source.replace(/^\uFEFF/, "");
  const empty = /^---[ \t]*\r?\n---[ \t]*(?:\r?\n|$)/.exec(text);
  if (empty) return { yaml: "", body: text.slice(empty[0].length) };
  const match = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(text);
  if (!match) return { yaml: null, body: source };
  return { yaml: match[1], body: text.slice(match[0].length) };
}

/**
 * Preview SKILL.md without letting `---` render as thematic breaks.
 * Frontmatter becomes a YAML fence; the body stays markdown.
 */
export function previewMarkdownWithFrontmatter(source: string): string {
  const { yaml, body } = splitMarkdownFrontmatter(source);
  if (yaml == null) return source;
  const trimmedYaml = yaml.replace(/\s+$/, "");
  const rest = body.replace(/^\s+/, "");
  if (!trimmedYaml) return rest;
  const fenced = `\`\`\`yaml\n${trimmedYaml}\n\`\`\``;
  return rest ? `${fenced}\n\n${rest}` : fenced;
}
