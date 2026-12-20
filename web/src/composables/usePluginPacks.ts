import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import type { HealthStatus } from "@/composables/useResourceCatalog";

export interface PluginPackConfigField {
  key: string;
  label: string;
  secret: boolean;
  required: boolean;
  hint?: string;
  placeholder?: string;
  setup_url?: string;
}

export interface PluginPackSkill {
  skill_id: string;
  name: string;
  description: string;
}

export type PluginOAuthStatus = "none" | "unconfigured" | "unauthorized" | "authorized" | "expired";
export type PluginOAuthFlow = "authorization_code" | "device_code";

export interface PluginOAuthDeviceStart {
  device_session_id: string;
  user_code: string;
  verification_uri: string;
  verification_uri_complete: string;
  expires_in: number;
  interval: number;
}

export interface PluginOAuthDevicePoll {
  status: "pending" | "authorized";
  interval?: number;
  pack?: PluginPackDetail;
}

export interface PluginPackSummary {
  id: string;
  name: string;
  description?: string;
  version: string;
  enabled: boolean;
  user_enabled: boolean;
  has_credentials: boolean;
  has_user_credentials: boolean;
  platform_configured?: boolean;
  oauth_status?: PluginOAuthStatus;
  oauth_client_scope?: "platform" | "user" | null;
  oauth_flow?: PluginOAuthFlow | null;
  needs_config: boolean;
  auth_scope: "platform" | "user";
  auth_method: "none" | "api_key" | "oauth";
  health_status: HealthStatus;
  health_message?: string | null;
  icon_url?: string | null;
  skill_count?: number;
  resource_id?: string;
  mcp_resource_id?: string;
  has_mcp: boolean;
  has_skills: boolean;
  has_egress_credentials: boolean;
}

export interface PluginPackDetail extends PluginPackSummary {
  config_fields: PluginPackConfigField[];
  skills: PluginPackSkill[];
  examples?: string[];
  oauth_redirect_uri?: string | null;
  mcp?: {
    transport?: string;
    url?: string;
    timeout_ms?: number;
    headers?: Record<string, string>;
  } | null;
}

function formatError(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "detail" in detail) {
    const inner = (detail as { detail: unknown }).detail;
    if (typeof inner === "string") return inner;
  }
  return fallback;
}

export function usePluginPacks() {
  const packs = ref<PluginPackSummary[]>([]);
  const loading = ref(false);
  const error = ref<string | null>(null);

  async function fetchPacks(): Promise<void> {
    const initial = !packs.value.length;
    if (initial) loading.value = true;
    error.value = null;
    try {
      const res = await apiFetch("/api/resources/plugin-packs");
      if (!res.ok) {
        error.value = t("common.error.withStatus", {
          message: t("resources.pluginPacks.loadFailed"),
          status: res.status,
        });
        packs.value = [];
        return;
      }
      const data = await res.json();
      packs.value = (data.items || []) as PluginPackSummary[];
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("resources.pluginPacks.loadFailed");
      packs.value = [];
    } finally {
      if (initial) loading.value = false;
    }
  }

  async function fetchDetail(packId: string): Promise<PluginPackDetail | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/plugin-packs/${encodeURIComponent(packId)}`);
      if (!res.ok) {
        error.value = t("common.error.withStatus", {
          message: t("resources.pluginPacks.detailLoadFailed"),
          status: res.status,
        });
        return null;
      }
      return (await res.json()) as PluginPackDetail;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("resources.pluginPacks.detailLoadFailed");
      return null;
    }
  }

  async function patchPack(
    packId: string,
    body: { enabled?: boolean; credentials?: Record<string, string> },
  ): Promise<PluginPackDetail | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/plugin-packs/${encodeURIComponent(packId)}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", { message: t("common.error.save"), status: res.status }),
        );
        return null;
      }
      const next = (await res.json()) as PluginPackDetail;
      packs.value = packs.value.map((pack) =>
        pack.id === packId
          ? {
              ...pack,
              enabled: next.enabled,
              has_credentials: next.has_credentials,
              platform_configured: next.platform_configured,
              needs_config: next.needs_config,
              oauth_status: next.oauth_status,
              oauth_client_scope: next.oauth_client_scope,
              health_status: next.health_status,
              health_message: next.health_message,
            }
          : pack,
      );
      return next;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.save");
      return null;
    }
  }

  async function saveOptIn(
    packId: string,
    body: { enabled?: boolean; credentials?: Record<string, string> },
  ): Promise<PluginPackDetail | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/plugin-packs/${encodeURIComponent(packId)}/opt-in`, {
        method: "PATCH",
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", {
            message: t("resources.pluginPacks.optInFailed"),
            status: res.status,
          }),
        );
        return null;
      }
      const next = (await res.json()) as PluginPackDetail;
      packs.value = packs.value.map((pack) =>
        pack.id === packId
          ? {
              ...pack,
              user_enabled: next.user_enabled,
              has_user_credentials: next.has_user_credentials,
              platform_configured: next.platform_configured,
              oauth_status: next.oauth_status,
              oauth_client_scope: next.oauth_client_scope,
              needs_config: next.needs_config,
              has_credentials: next.has_credentials,
            }
          : pack,
      );
      return next;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("resources.pluginPacks.optInFailed");
      return null;
    }
  }

  async function setUserEnabled(packId: string, enabled: boolean): Promise<PluginPackDetail | null> {
    return saveOptIn(packId, { enabled });
  }

  async function startOAuth(packId: string): Promise<string | null> {
    error.value = null;
    try {
      const res = await apiFetch(
        `/api/resources/plugin-packs/${encodeURIComponent(packId)}/oauth/authorize`,
        {
          method: "POST",
        },
      );
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", {
            message: t("portal.pluginServices.oauthStartFailed"),
            status: res.status,
          }),
        );
        return null;
      }
      const data = (await res.json()) as { authorize_url?: string };
      return data.authorize_url || null;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("portal.pluginServices.oauthStartFailed");
      return null;
    }
  }

  async function disconnectOAuth(packId: string): Promise<PluginPackDetail | null> {
    error.value = null;
    try {
      const res = await apiFetch(`/api/resources/plugin-packs/${encodeURIComponent(packId)}/oauth`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", {
            message: t("portal.pluginServices.oauthDisconnectFailed"),
            status: res.status,
          }),
        );
        return null;
      }
      const next = (await res.json()) as PluginPackDetail;
      packs.value = packs.value.map((pack) =>
        pack.id === packId
          ? {
              ...pack,
              user_enabled: next.user_enabled,
              has_user_credentials: next.has_user_credentials,
              platform_configured: next.platform_configured,
              oauth_status: next.oauth_status,
              needs_config: next.needs_config,
              has_credentials: next.has_credentials,
            }
          : pack,
      );
      return next;
    } catch (exc) {
      error.value =
        exc instanceof Error ? exc.message : t("portal.pluginServices.oauthDisconnectFailed");
      return null;
    }
  }

  async function startOAuthDevice(packId: string): Promise<PluginOAuthDeviceStart | null> {
    error.value = null;
    try {
      const res = await apiFetch(
        `/api/resources/plugin-packs/${encodeURIComponent(packId)}/oauth/device/start`,
        {
          method: "POST",
        },
      );
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", {
            message: t("portal.pluginServices.oauthStartFailed"),
            status: res.status,
          }),
        );
        return null;
      }
      return (await res.json()) as PluginOAuthDeviceStart;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("portal.pluginServices.oauthStartFailed");
      return null;
    }
  }

  async function pollOAuthDevice(
    packId: string,
    deviceSessionId: string,
  ): Promise<PluginOAuthDevicePoll | null> {
    try {
      const res = await apiFetch(
        `/api/resources/plugin-packs/${encodeURIComponent(packId)}/oauth/device/poll`,
        {
          method: "POST",
          body: JSON.stringify({ device_session_id: deviceSessionId }),
        },
      );
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        error.value = formatError(
          payload,
          t("common.error.withStatus", {
            message: t("portal.pluginServices.oauthStartFailed"),
            status: res.status,
          }),
        );
        return null;
      }
      const data = (await res.json()) as PluginOAuthDevicePoll;
      if (data.status === "authorized" && data.pack) {
        const next = data.pack;
        packs.value = packs.value.map((pack) =>
          pack.id === packId
            ? {
                ...pack,
                user_enabled: next.user_enabled,
                has_user_credentials: next.has_user_credentials,
                platform_configured: next.platform_configured,
                oauth_status: next.oauth_status,
                oauth_client_scope: next.oauth_client_scope,
                oauth_flow: next.oauth_flow,
                needs_config: next.needs_config,
                has_credentials: next.has_credentials,
              }
            : pack,
        );
      }
      return data;
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("portal.pluginServices.oauthStartFailed");
      return null;
    }
  }

  return {
    packs,
    loading,
    error,
    fetchPacks,
    fetchDetail,
    patchPack,
    setUserEnabled,
    saveOptIn,
    startOAuth,
    startOAuthDevice,
    pollOAuthDevice,
    disconnectOAuth,
  };
}
