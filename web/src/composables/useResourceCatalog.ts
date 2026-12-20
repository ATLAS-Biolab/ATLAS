import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";

// —— Types matching the JSON Schema contracts (contracts/resources/*) ——
export interface ResourceScope {
  type: "user" | "public";
  user_id?: string;
}

export type ResourceKind =
  | "mcp_server"
  | "database"
  | "http_api"
  | "workspace_path"
  | "skill"
  | "plugin"
  | "agent_profile"
  | "team_profile"
  | "cloud_service"
  | "software_package"
  | "compute_host";

export type HealthStatus = "unknown" | "ok" | "degraded" | "error";

export type FormFieldType =
  | "text"
  | "textarea"
  | "number"
  | "boolean"
  | "select"
  | "multiselect"
  | "keyvalue"
  | "array"
  | "path";

export type Acquisition = "manual" | "install" | "oauth";
export type OptionSource = "skills" | "tools" | "plugins" | "agent_profiles" | "team_templates";

export interface ResourceOption {
  value: string;
  label: string;
  description?: string;
  coordination?: Record<string, unknown>;
  members?: Array<{ key: string; name: string; agent_id?: string }>;
}

export interface FormField {
  name: string;
  label: string;
  type?: FormFieldType;
  required?: boolean;
  secret?: boolean;
  hint?: string;
  placeholder?: string;
  default?: unknown;
  options?: string[];
  options_source?: OptionSource;
  auto?: boolean;
}

export interface KindForm {
  kind: ResourceKind;
  label: string;
  icon: string;
  description: string;
  acquisitions: Acquisition[];
  fields: FormField[];
  doc_url?: string;
}

export type ResourceOptions = Partial<Record<OptionSource, ResourceOption[]>>;

export interface ResourceBinding {
  id: string;
  kind: ResourceKind;
  name: string;
  slug: string;
  scope: ResourceScope;
  enabled: boolean;
  config: Record<string, unknown>;
  health_status: HealthStatus;
  health_message: string | null;
  origin: "local" | "system";
  source_ref: string | null;
  version: string | null;
  latest_version: string | null;
  update_status: "unknown" | "current" | "update_available" | "pinned";
  capabilities: string[];
  tags: string[];
  license: Record<string, unknown> | null;
  // Official catalog display metadata (origin === "system" only)
  description?: string;
  category?: string;
  doc_url?: string;
  tool_source?: { namespace?: string; plugin?: string; path?: string };
  has_credentials?: boolean;
  created_at: string;
  updated_at: string;
}

export interface ResourceCreatePayload {
  kind: ResourceKind;
  name: string;
  slug: string;
  scope: ResourceScope;
  enabled?: boolean;
  config?: Record<string, unknown>;
  credentials?: Record<string, string>;
}

export interface ResourcePatchPayload {
  name?: string;
  enabled?: boolean;
  config?: Record<string, unknown>;
  credentials?: Record<string, string>;
}

export interface SkillInstallPayload {
  content?: string;
  url?: string;
  overwrite?: boolean;
}

export interface InstalledSkill {
  skill_id: string;
  name: string;
  description: string;
}

export interface ResourceListParams {
  scope_type?: ResourceScope["type"];
  scope_user_id?: string;
  kind?: ResourceKind;
  enabled?: boolean;
  tag?: string;
}

interface HealthResult {
  health_status: HealthStatus;
  health_message: string | null;
}

/** Where the MCP tool catalog came from: live → cache → stale → static → unavailable. */
export type McpToolSource = "live" | "cache" | "stale" | "static" | "unavailable";

export interface ComputeHostKeygenResult {
  resource: ResourceBinding;
  public_key: string;
  key_fingerprint: string;
  algorithm: string;
  install_command: string;
}

export interface ComputeHostProbeResult {
  resource: ResourceBinding;
  probe: Record<string, unknown>;
}

export async function generateComputeHostKey(
  resourceId: string,
): Promise<ComputeHostKeygenResult> {
  const res = await apiFetch(`/api/compute-hosts/${encodeURIComponent(resourceId)}/generate-key`, {
    method: "POST",
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${res.status}`);
  }
  return body as ComputeHostKeygenResult;
}

export async function probeComputeHost(
  resourceId: string,
  options: { trustOnFirstUse?: boolean } = {},
): Promise<ComputeHostProbeResult> {
  const res = await apiFetch(`/api/compute-hosts/${encodeURIComponent(resourceId)}/probe`, {
    method: "POST",
    body: JSON.stringify({ trust_on_first_use: Boolean(options.trustOnFirstUse) }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = body?.detail;
    const err = new Error(
      typeof detail === "string"
        ? detail
        : typeof detail?.message === "string"
          ? detail.message
          : `HTTP ${res.status}`,
    ) as Error & { code?: string; observedFingerprint?: string };
    if (detail && typeof detail === "object") {
      err.code = detail.code;
      err.observedFingerprint = detail.observed_fingerprint;
    }
    throw err;
  }
  return body as ComputeHostProbeResult;
}

export async function upgradeComputeHostToKey(
  resourceId: string,
): Promise<{ resource: ResourceBinding; public_key: string; key_fingerprint: string }> {
  const res = await apiFetch(`/api/compute-hosts/${encodeURIComponent(resourceId)}/upgrade-to-key`, {
    method: "POST",
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : typeof detail?.message === "string"
          ? detail.message
          : `HTTP ${res.status}`,
    );
  }
  return body as { resource: ResourceBinding; public_key: string; key_fingerprint: string };
}

export interface McpToolInfo {
  remote_name: string;
  /** `mcp__{slug}__{tool}` when exposed to the model; null when filtered/capped out. */
  registry_name: string | null;
  title: string | null;
  description: string;
  input_schema: Record<string, unknown>;
  read_only: boolean | null;
  destructive: boolean | null;
  enabled: boolean;
}

export interface McpToolCatalog {
  resource_id: string;
  slug: string;
  source: McpToolSource;
  error: string | null;
  server_name: string | null;
  discovered_at: string | null;
  /** False when `mcp.enabled=false` or the SDK extra is missing — every call degrades. */
  client_available: boolean;
  tools: McpToolInfo[];
}

/** GET /api/resources/{id}/mcp-tools — standalone so detail panels can call it without a list store. */
export async function fetchMcpTools(
  resourceId: string,
  options?: { refresh?: boolean },
): Promise<McpToolCatalog> {
  const qs = options?.refresh ? "?refresh=true" : "";
  const res = await apiFetch(`/api/resources/${encodeURIComponent(resourceId)}/mcp-tools${qs}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(
      formatError(body, t("common.error.withStatus", { message: t("resources.mcp.loadFailed"), status: res.status })),
    );
  }
  return (await res.json()) as McpToolCatalog;
}

function formatError(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "detail" in detail) {
    const inner = (detail as { detail: unknown }).detail;
    if (typeof inner === "string") return inner;
  }
  return fallback;
}

export function useResourceCatalog() {
  const resources = ref<ResourceBinding[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);

  async function fetchResources(params?: ResourceListParams): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      const query = new URLSearchParams();
      if (params?.scope_type) query.set("scope_type", params.scope_type);
      if (params?.scope_user_id) query.set("scope_user_id", params.scope_user_id);
      if (params?.kind) query.set("kind", params.kind);
      if (params?.enabled !== undefined) query.set("enabled", String(params.enabled));
      if (params?.tag) query.set("tag", params.tag);
      const qs = query.toString();
      const res = await apiFetch(`/api/resources${qs ? `?${qs}` : ""}`);
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.loadResources"), status: res.status });
        return;
      }
      const data = await res.json();
      resources.value = (data.items || []) as ResourceBinding[];
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.loadResources");
    } finally {
      loading.value = false;
    }
  }

  async function createResource(
    payload: ResourceCreatePayload,
  ): Promise<ResourceBinding | null> {
    error.value = null;
    try {
      const res = await apiFetch("/api/resources", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.create"), status: res.status }));
        return null;
      }
      const data = await res.json();
      const binding = data.resource as ResourceBinding;
      resources.value = [...resources.value, binding];
      return binding;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.create");
      return null;
    }
  }

  async function updateResource(
    id: string,
    payload: ResourcePatchPayload,
  ): Promise<ResourceBinding | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/${id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.update"), status: res.status }));
        return null;
      }
      const data = await res.json();
      const binding = data.resource as ResourceBinding;
      resources.value = resources.value.map((r) => (r.id === id ? binding : r));
      return binding;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.update");
      return null;
    }
  }

  async function deleteResource(id: string): Promise<boolean> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/${id}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.delete"), status: res.status }));
        return false;
      }
      resources.value = resources.value.filter((r) => r.id !== id);
      return true;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.delete");
      return false;
    }
  }

  async function checkHealth(id: string): Promise<HealthResult | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/${id}/health`, {
        method: "POST",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.healthCheck"), status: res.status }));
        return null;
      }
      const result = (await res.json()) as HealthResult;
      resources.value = resources.value.map((r) =>
        r.id === id
          ? { ...r, health_status: result.health_status, health_message: result.health_message }
          : r,
      );
      return result;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.healthCheck");
      return null;
    }
  }

  async function fetchKinds(): Promise<KindForm[]> {
    error.value = null;
    try {
      const res = await apiFetch("/api/resources/kinds");
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.loadResourceKinds"), status: res.status });
        return [];
      }
      const data = await res.json();
      return (data.items || []) as KindForm[];
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.loadResourceKinds");
      return [];
    }
  }

  async function fetchOptions(source?: OptionSource): Promise<ResourceOptions> {
    try {
      const qs = source ? `?source=${source}` : "";
      const res = await apiFetch(`/api/resources/options${qs}`);
      if (!res.ok) return {};
      return (await res.json()) as ResourceOptions;
    } catch {
      return {};
    }
  }

  async function installSkill(payload: SkillInstallPayload): Promise<InstalledSkill | null> {
    error.value = null;
    try {
      const res = await apiFetch("/api/resources/skills/install", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.install"), status: res.status }));
        return null;
      }
      const data = await res.json();
      return data.skill as InstalledSkill;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.install");
      return null;
    }
  }

  async function startOAuth(resourceId: string): Promise<string | null> {    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/oauth/${resourceId}/authorize`, {
        method: "POST",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        error.value = formatError(body, t("common.error.withStatus", { message: t("common.error.startOauth"), status: res.status }));
        return null;
      }
      const data = await res.json();
      return (data.authorize_url as string) || null;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.startOauth");
      return null;
    }
  }

  return {
    resources,
    loading,
    error,
    fetchResources,
    createResource,
    updateResource,
    deleteResource,
    checkHealth,
    fetchKinds,
    fetchOptions,
    installSkill,
    startOAuth,
  };
}
