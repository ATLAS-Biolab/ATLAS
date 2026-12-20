import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";

// ── Types ──────────────────────────────────────────────────────────────────

export type AgentCategory = "main" | "worker" | "team_member" | "team_orchestration";
export type AgentRoleKind = "primary" | "specialist" | "generic" | "team_member" | "internal";
export type ApprovalPolicy = "bubble" | "auto_deny";
export type MemoryAccess = "none" | "read_only" | "read_write";

export interface SkillBindingSpec {
  mode: "none" | "explicit" | "catalog";
  ids: string[];
  preload: boolean;
}

export interface McpBindingSpec {
  mode: "none" | "explicit" | "inherit";
  slugs: string[];
}

export interface AgentConfig {
  agent_id: string;
  name: string;
  description: string;
  instructions: string;
  /** Final main-session prompt (code + catalog + skills + platform rules). */
  resolved_system_prompt?: string | null;
  tools: string[];
  skills: string[];
  category: AgentCategory;
  role_kind?: AgentRoleKind;
  approval_policy?: ApprovalPolicy;
  memory_access?: MemoryAccess | null;
  skill_binding?: SkillBindingSpec | null;
  mcp_binding?: McpBindingSpec;
  permission_rules?: Array<Record<string, unknown>>;
  scope: "public" | "user";
  model: string | null;
  thinking_enabled: boolean | null;
  thinking_effort: string | null;
  created_by: string | null;
  is_active: boolean;
  created_at: string | null;
  updated_at: string | null;
  is_main?: boolean;
}

export interface AgentCreatePayload {
  name: string;
  instructions: string;
  description?: string;
  tools?: string[];
  skills?: string[];
  scope?: "public" | "user";
  category?: Exclude<AgentCategory, "main">;
  role_kind?: Exclude<AgentRoleKind, "primary">;
  approval_policy?: ApprovalPolicy;
  memory_access?: MemoryAccess | null;
  skill_binding?: SkillBindingSpec;
  mcp_binding?: McpBindingSpec;
  permission_rules?: Array<Record<string, unknown>>;
  agent_id?: string;
  model?: string;
  thinking_enabled?: boolean | null;
  thinking_effort?: string | null;
}

export interface AgentUpdatePayload {
  name?: string;
  description?: string;
  instructions?: string;
  tools?: string[];
  skills?: string[];
  is_active?: boolean;
  role_kind?: AgentRoleKind;
  approval_policy?: ApprovalPolicy;
  memory_access?: MemoryAccess | null;
  skill_binding?: SkillBindingSpec;
  mcp_binding?: McpBindingSpec;
  permission_rules?: Array<Record<string, unknown>>;
  model?: string;
  thinking_enabled?: boolean | null;
  thinking_effort?: string | null;
}

export type ToolOptionSource = "builtin" | "pack" | "group";

export interface ToolOption {
  value: string;
  label: string;
  description: string;
  source: ToolOptionSource;
}

export interface ToolGroupOption {
  value: string;
  label: string;
  description: string;
  members: string[];
}

export interface SkillOption {
  value: string;
  label: string;
  description: string;
  layer?: string;
}

export interface McpServerOption {
  value: string;
  label: string;
  description: string;
  scope: string;
}

// ── Composable ─────────────────────────────────────────────────────────────

export function formatAgentApiError(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object") {
    const rec = detail as { detail?: unknown; message?: unknown };
    if (typeof rec.detail === "string" && rec.detail.trim()) return rec.detail;
    if (Array.isArray(rec.detail) && rec.detail.length > 0) {
      const parts = rec.detail
        .map((item) => {
          if (typeof item === "string") return item.trim();
          if (!item || typeof item !== "object") return "";
          const entry = item as { loc?: unknown; msg?: unknown };
          const msg = typeof entry.msg === "string" ? entry.msg.trim() : "";
          if (!msg) return "";
          const locParts = Array.isArray(entry.loc)
            ? entry.loc
                .map((seg) => String(seg))
                .filter((seg, idx) => !(idx === 0 && seg === "body"))
            : [];
          return locParts.length ? `${locParts.join(".")}: ${msg}` : msg;
        })
        .filter(Boolean);
      if (parts.length) return parts.join("; ");
    }
    if (typeof rec.message === "string" && rec.message.trim()) return rec.message;
  }
  return fallback;
}

const formatError = formatAgentApiError;

export function useAgents() {
  const agents = ref<AgentConfig[]>([]);
  const toolOptions = ref<ToolOption[]>([]);
  const toolGroupOptions = ref<ToolGroupOption[]>([]);
  const builtinToolNames = ref<string[]>([]);
  const skillOptions = ref<SkillOption[]>([]);
  const mcpServerOptions = ref<McpServerOption[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);

  async function fetchToolOptions(): Promise<void> {
    try {
      const res = await apiFetch("/api/agents/tools/options");
      if (res.ok) {
        const data = await res.json();
        toolOptions.value = (data.tools || []) as ToolOption[];
        toolGroupOptions.value = (data.tool_groups || []) as ToolGroupOption[];
        builtinToolNames.value = (data.builtin_names || []) as string[];
      }
    } catch {
      // Tool options fetch is non-critical; silently ignore.
    }
  }

  async function fetchCapabilityOptions(): Promise<void> {
    try {
      const res = await apiFetch("/api/agents/capabilities/options");
      if (res.ok) {
        const data = await res.json();
        toolOptions.value = (data.tools || []) as ToolOption[];
        toolGroupOptions.value = (data.tool_groups || []) as ToolGroupOption[];
        builtinToolNames.value = (data.builtin_names || []) as string[];
        skillOptions.value = (data.skills || []) as SkillOption[];
        mcpServerOptions.value = (data.mcp_servers || []) as McpServerOption[];
        return;
      }
    } catch {
      // Fall back to legacy separate option endpoints if needed.
    }
    await Promise.all([fetchToolOptions(), fetchSkillOptions()]);
  }

  async function fetchSkillOptions(): Promise<void> {
    try {
      const res = await apiFetch("/api/resources/options?source=skills");
      if (res.ok) {
        const data = await res.json();
        skillOptions.value = (data.skills || []) as SkillOption[];
      }
    } catch {
      // Skill options fetch is non-critical; silently ignore.
    }
  }

  async function fetchAgents(category?: string): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      const query = category ? `?category=${encodeURIComponent(category)}` : "";
      const res = await apiFetch(`/api/agents${query}`);
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.loadAgents"), status: res.status });
        return;
      }
      const data = await res.json();
      agents.value = ((data.agents || []) as AgentConfig[]).map((agent) => ({
        ...agent,
        skills: agent.skills || [],
        resolved_system_prompt: agent.resolved_system_prompt ?? null,
        is_main: agent.is_main ?? (agent.category === "main" || agent.role_kind === "primary"),
      }));
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.loadAgents");
    } finally {
      loading.value = false;
    }
  }

  async function getAgent(agentId: string): Promise<AgentConfig | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/agents/${encodeURIComponent(agentId)}`);
      if (!res.ok) return null;
      const agent = (await res.json()) as AgentConfig;
      return {
        ...agent,
        skills: agent.skills || [],
        is_main: agent.is_main ?? (agent.category === "main" || agent.role_kind === "primary"),
      };
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.getAgent");
      return null;
    }
  }

  async function createAgent(payload: AgentCreatePayload): Promise<AgentConfig | null> {
    error.value = null;
    try {
      const res = await apiFetch("/api/agents", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        error.value = formatError(body, t("common.error.createAgent"));
        return null;
      }
      return (await res.json()) as AgentConfig;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.createAgent");
      return null;
    }
  }

  async function updateAgent(
    agentId: string,
    payload: AgentUpdatePayload,
  ): Promise<AgentConfig | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/agents/${encodeURIComponent(agentId)}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        error.value = formatError(body, t("common.error.updateAgent"));
        return null;
      }
      return (await res.json()) as AgentConfig;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.updateAgent");
      return null;
    }
  }

  async function deleteAgent(agentId: string): Promise<boolean> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/agents/${encodeURIComponent(agentId)}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        error.value = formatError(body, t("common.error.deleteAgent"));
        return false;
      }
      return true;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.deleteAgent");
      return false;
    }
  }

  return {
    agents,
    toolOptions,
    toolGroupOptions,
    builtinToolNames,
    skillOptions,
    mcpServerOptions,
    loading,
    error,
    fetchAgents,
    fetchToolOptions,
    fetchCapabilityOptions,
    fetchSkillOptions,
    getAgent,
    createAgent,
    updateAgent,
    deleteAgent,
  };
}
