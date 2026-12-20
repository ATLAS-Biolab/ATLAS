import { t } from "@/i18n";
import type { DisplayMessage } from "@/types/message";

/**
 * Single source of truth for user-facing tool names, localized action labels,
 * icons, and UI visibility roles across ChatPanel, SubagentRunCard, Review,
 * and PermissionBubble.
 *
 * Storage/wire keys for MCP allowlists keep the legacy `mcp__<group>__<tool>`
 * form for backwards compatibility; all user-facing UI renders `<group>:<tool>`.
 */

export function formatToolDisplayName(name: string | null | undefined): string {
  const raw = String(name || "").trim();
  if (!raw) return "";
  if (raw.startsWith("mcp__")) {
    const rest = raw.slice(5);
    const sep = rest.indexOf("__");
    if (sep > 0 && sep + 2 < rest.length) {
      return `${rest.slice(0, sep)}:${rest.slice(sep + 2)}`;
    }
  }
  return raw;
}

export function resolveDisplayToolName(msg: {
  tool_name?: string | null;
  tool_params?: string | null;
  data?: Record<string, unknown> | null;
}): string {
  const raw = String(msg.tool_name || "").trim();
  if (raw !== "tool_call") {
    return formatToolDisplayName(raw);
  }
  const data = msg.data;
  if (data && typeof data === "object") {
    const deferred = typeof data.deferred_tool === "string" ? data.deferred_tool.trim() : "";
    if (deferred) return formatToolDisplayName(deferred);
    const tp = data.tool_params;
    if (tp && typeof tp === "object") {
      const target =
        typeof (tp as Record<string, unknown>).name === "string"
          ? String((tp as Record<string, unknown>).name).trim()
          : "";
      if (target) return formatToolDisplayName(target);
    }
  }
  if (typeof msg.tool_params === "string" && msg.tool_params.trim().startsWith("{")) {
    try {
      const parsed = JSON.parse(msg.tool_params) as Record<string, unknown>;
      const target = typeof parsed.name === "string" ? parsed.name.trim() : "";
      if (target) return formatToolDisplayName(target);
    } catch {
      // Malformed or partial JSON while tool arguments are still streaming.
    }
  }
  return raw;
}

/**
 * Built-in UI-surface / side-channel / meta-proxy tools that NEVER render as raw
 * "正在调用 <tool>" status badges (aligned with backend `ToolMetadata.ui_role`).
 */
export const SILENT_STATUS_TOOLS = new Set([
  "todo_write",
  "ask_user",
  "smiles_draw",
  "chat_ui",
  "tool_call",
  "memory_remember",
  "dream_finish",
]);

export function isSilentStatusTool(name: string | null | undefined): boolean {
  const normalized = formatToolDisplayName(name).toLowerCase();
  return Boolean(normalized) && SILENT_STATUS_TOOLS.has(normalized);
}

export function isDelegationToolName(name: string | null | undefined): boolean {
  const normalized = formatToolDisplayName(name).toLowerCase();
  return (
    normalized === "delegate" ||
    normalized === "call_agent" ||
    normalized === "call_subagent"
  );
}

// Friendly localized action labels for every built-in and first-party tool.
// Ordered from most specific to prefix match (`skill_publish` MUST precede `/^skill_/i`).
export const TOOL_LABELS: ReadonlyArray<[RegExp, string, string, string]> = [
  [/^(web_search)$|tavily|bing_search|google_search|\bserp\b/i, "enums.tool.webSearch", "i-globe", "enums.tool.webSearchNow"],
  [/^(generate_image)$/i, "enums.tool.imageGen", "i-image", "enums.tool.imageGenNow"],
  [/^(emit_artifact)$/i, "enums.tool.previewOpen", "i-eye", "enums.tool.previewOpenNow"],
  [/^(url_fetch)$|browse_page|web_crawl/i, "enums.tool.urlFetch", "i-globe", "enums.tool.urlFetchNow"],
  [/^(file_read|grep|preview_file)$/i, "enums.tool.fileRead", "i-doc", "enums.tool.fileReadNow"],
  [/^(file_write|file_edit|multi_edit)$/i, "enums.tool.fileWrite", "i-doc", "enums.tool.fileWriteNow"],
  [/^(bash|python|shell)$/i, "enums.tool.exec", "i-terminal", "enums.tool.execNow"],
  [/^(ls|tree|glob)$/i, "enums.tool.listDir", "i-folder", "enums.tool.listDirNow"],
  [/^(project_list|project_overview)$/i, "enums.tool.projectList", "i-folder", "enums.tool.projectListNow"],
  [/^(project_files)$/i, "enums.tool.projectFiles", "i-folder", "enums.tool.projectFilesNow"],
  [/^(session_turns|turn_read)$/i, "enums.tool.sessionHistory", "i-doc", "enums.tool.sessionHistoryNow"],
  [/^(session_read|session_search|run_read)$/i, "enums.tool.reviewRead", "i-doc", "enums.tool.reviewReadNow"],
  [/^(review_suggest)$/i, "enums.tool.reviewSuggest", "i-sparkle", "enums.tool.reviewSuggestNow"],
  [/^(project_create)$/i, "enums.tool.projectCreate", "i-folder", "enums.tool.projectCreateNow"],
  [/^(project_dispatch)$/i, "enums.tool.projectDispatch", "i-send", "enums.tool.projectDispatchNow"],
  [/^(dream_loops)$/i, "enums.tool.dreamLoops", "i-bolt", "enums.tool.dreamLoopsNow"],
  [/^(skill_publish)$/i, "enums.tool.skillPublish", "i-skill", "enums.tool.skillPublishNow"],
  [/^memory_/i, "enums.tool.memory", "i-brain", "enums.tool.memoryNow"],
  [/^skill_/i, "enums.tool.skill", "i-skill", "enums.tool.skillNow"],
  [/^(tool_search)$/i, "enums.tool.toolSearch", "i-search", "enums.tool.toolSearchNow"],
  [/^(package_list)$/i, "enums.tool.packageList", "i-terminal", "enums.tool.packageListNow"],
  [/^(shared_publish)$/i, "enums.tool.sharedPublish", "i-share", "enums.tool.sharedPublishNow"],
  [/^(list_agents)$/i, "enums.tool.listAgents", "i-bot", "enums.tool.listAgentsNow"],
  [/^(viz_help)$/i, "enums.tool.vizHelp", "i-eye", "enums.tool.vizHelpNow"],
  [/^(expand_tool_result)$/i, "enums.tool.expandResult", "i-doc", "enums.tool.expandResultNow"],
  [/^(ask_user)$/i, "enums.tool.askUser", "i-sparkle", "enums.tool.askUserNow"],
  [/^(chat_ui)$/i, "enums.tool.chatUi", "i-sparkle", "enums.tool.chatUiNow"],
  [/^(todo_write)$/i, "enums.tool.todoWrite", "i-check", "enums.tool.todoWriteNow"],
  [/^(hpc_list|hpc_detail)$/i, "enums.tool.hpcList", "i-bolt", "enums.tool.hpcListNow"],
  [/^(hpc_submit)$/i, "enums.tool.hpcSubmit", "i-bolt", "enums.tool.hpcSubmitNow"],
  [/^(hpc_status)$/i, "enums.tool.hpcStatus", "i-bolt", "enums.tool.hpcStatusNow"],
  [/^(hpc_cancel)$/i, "enums.tool.hpcCancel", "i-bolt", "enums.tool.hpcCancelNow"],
  [/^(ssh_hosts)$/i, "enums.tool.sshHosts", "i-terminal", "enums.tool.sshHostsNow"],
  [/^(ssh_exec)$/i, "enums.tool.sshExec", "i-terminal", "enums.tool.sshExecNow"],
  [/^(ssh_submit)$/i, "enums.tool.sshSubmit", "i-bolt", "enums.tool.sshSubmitNow"],
  [/^(ssh_job)$/i, "enums.tool.sshJob", "i-bolt", "enums.tool.sshJobNow"],
  [/^(ssh_sync)$/i, "enums.tool.sshSync", "i-folder", "enums.tool.sshSyncNow"],
  [/^chem\./i, "enums.tool.chem", "i-bolt", "enums.tool.chemNow"],
  [/^bio\./i, "enums.tool.bio", "i-search", "enums.tool.bioNow"],
  [/^lit\./i, "enums.tool.litSearch", "i-search", "enums.tool.litSearchNow"],
  [/^dock\./i, "enums.tool.dock", "i-bolt", "enums.tool.dockNow"],
  [/^(delegate|call_agent|call_subagent)$/i, "enums.tool.delegate", "i-bot", "enums.tool.delegateNow"],
];

export function resolveToolDisplayMeta(
  name: string | null | undefined,
  pending: boolean,
): { label: string; icon: string } {
  const formatted = formatToolDisplayName(name);
  if (!formatted || formatted.toLowerCase() === "tool_call") {
    return {
      label: t(pending ? "enums.tool.calledNow" : "enums.tool.called"),
      icon: "i-bolt",
    };
  }
  for (const [re, doneKey, icon, nowKey] of TOOL_LABELS) {
    if (re.test(formatted)) {
      return { label: t(pending ? nowKey : doneKey), icon };
    }
  }
  return {
    label: t(pending ? "enums.tool.calledNamedNow" : "enums.tool.calledNamed", {
      name: formatted,
    }),
    icon: "i-bolt",
  };
}

export function toolMetaForMessage(
  msg: DisplayMessage,
  pending: boolean,
): { label: string; icon: string } {
  return resolveToolDisplayMeta(resolveDisplayToolName(msg), pending);
}

export function toolNowLabel(name: string | null | undefined): string {
  return resolveToolDisplayMeta(name, true).label;
}

/**
 * Format a sub-agent step message for the SubagentRunCard live progress line
 * without leaking raw internal tool ids (`bash:`, `file_read:`, etc.).
 */
export function formatSubagentStepProgress(msg: DisplayMessage | null | undefined): string {
  if (!msg) return "";
  const mtype = String(msg.message_type || "");
  const style = String(msg.display_style || "");
  const isPending = mtype === "tool_call" || style === "tool_call";
  const isResult = mtype === "tool_result" || style === "tool_result";
  if (isPending || isResult) {
    const rawName = resolveDisplayToolName(msg);
    if (isSilentStatusTool(rawName)) return "";
    const { label } = resolveToolDisplayMeta(rawName, isPending);
    const content = String(msg.display_content || "").trim();
    if (content && content.toLowerCase() !== rawName.toLowerCase()) {
      return `${label} · ${content}`;
    }
    return label;
  }
  return String(msg.display_content || "").trim();
}
