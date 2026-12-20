import { apiFetch } from "@/api/client";

export function fetchAdminConfigSnapshot(): Promise<Response> {
  return apiFetch("/api/auth/admin/config");
}

export function patchAdminConfigValue(key: string, value: unknown): Promise<Response> {
  return apiFetch(`/api/auth/admin/config/${encodeURIComponent(key)}`, {
    method: "PATCH",
    json: { value },
  });
}

export type AdminConfigGroup = "email" | "storage" | "agent_policy";

export function patchAdminConfigBatch(
  values: Record<string, unknown>,
  group?: AdminConfigGroup | null,
): Promise<Response> {
  const payload: Record<string, unknown> = { values };
  if (group) payload.group = group;
  return apiFetch("/api/auth/admin/config", {
    method: "PATCH",
    json: payload,
  });
}

export function fetchAdminIntegrationsStatus(): Promise<Response> {
  return apiFetch("/api/auth/admin/integrations/status");
}

export function testAdminEmailIntegration(): Promise<Response> {
  return apiFetch("/api/auth/admin/integrations/email/test", { method: "POST" });
}

export function testAdminStorageIntegration(): Promise<Response> {
  return apiFetch("/api/auth/admin/integrations/storage/test", { method: "POST" });
}

export function fetchAdminRuntimeEndpoint(path: string): Promise<Response> {
  return apiFetch(path);
}

export function fetchAdminMonitoringSessions(params: URLSearchParams): Promise<Response> {
  return apiFetch(`/api/auth/admin/monitoring/sessions?${params}`);
}

export function fetchAdminMonitoringSessionMessages(
  sessionId: string,
  params: URLSearchParams,
): Promise<Response> {
  return apiFetch(
    `/api/auth/admin/monitoring/sessions/${encodeURIComponent(sessionId)}/messages?${params}`,
  );
}

export function fetchAdminMonitoringSessionMessage(
  sessionId: string,
  messageId: string,
): Promise<Response> {
  return apiFetch(
    `/api/auth/admin/monitoring/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}`,
  );
}
