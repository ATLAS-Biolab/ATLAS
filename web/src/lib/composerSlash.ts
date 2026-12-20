/** Composer `/` command line parsing. */

/** 斜杠命令开关：暂关闭菜单与执行；后续改为 true 即可恢复。 */
export const SLASH_COMMANDS_ENABLED = false;

export type SlashArgKind = "skill" | "model" | "agent" | "plan";

export interface SlashLine {
  /** Command name without leading `/`. Empty while the user has only typed `/`. */
  name: string;
  /** Text after the first whitespace. */
  arg: string;
  /** True once a space follows the command name (`/skill `). */
  hasSpace: boolean;
  raw: string;
}

const ARG_PICKER_COMMANDS = new Set<SlashArgKind>([
  "skill",
  // "mcp" — Composer 用 @ 选 MCP，不再走 /mcp 选择器
  "model",
  "agent",
  "plan",
]);

const IMMEDIATE_UI_COMMANDS = new Set(["help", "clear", "theme"]);

/** Parse the current composer line if it is a slash command (start of input). */
export function parseSlashLine(beforeCaret: string): SlashLine | null {
  if (!beforeCaret.startsWith("/")) return null;
  if (beforeCaret.includes("\n")) return null;
  const raw = beforeCaret;
  const rest = raw.slice(1);
  const space = rest.search(/\s/);
  if (space === -1) {
    return { name: rest, arg: "", hasSpace: false, raw };
  }
  return {
    name: rest.slice(0, space),
    arg: rest.slice(space + 1),
    hasSpace: true,
    raw,
  };
}

export function isArgPickerCommand(name: string): name is SlashArgKind {
  return ARG_PICKER_COMMANDS.has(name as SlashArgKind);
}

export function isImmediateUiCommand(name: string): boolean {
  return IMMEDIATE_UI_COMMANDS.has(name);
}

export function commandNeedsArgs(argsSchema: Record<string, unknown> | null | undefined): boolean {
  const required = argsSchema?.required;
  return Array.isArray(required) && required.length > 0;
}

/**
 * 输入框文本不再是这条 `/` 命令时丢掉暂存命令。
 * 全选清空后再打纯文本，不能把上一次的 slash 带进 query。
 * raw 未变时返回原对象，调用方可以跳过写入。
 */
export function reconcileStagedSlash<T extends { name: string; raw: string }>(
  text: string,
  staged: T | null,
  parsed: T | null,
): T | null {
  if (!staged) return null;
  if (!text.trim() || !parsed || parsed.name !== staged.name) return null;
  return parsed.raw === staged.raw ? staged : parsed;
}

/**
 * Hidden `/mcp off` 等命令式回合：content 就是 raw，不得画成用户气泡。
 * `/agent <id> <task...>` 属于 query 级委托，包含任务正文时应正常显示用户气泡。
 */
export function isCommandOnlyTurn(slashRaw: string | undefined | null, content: string): boolean {
  const raw = (slashRaw || "").trim();
  if (!raw || content.trim() !== raw) return false;
  if (/^\/agent(?:\s+|$)/i.test(raw)) {
    const tokens = raw.split(/\s+/).filter(Boolean);
    if (tokens.length >= 3) return false;
  }
  return true;
}
