import { apiFetch } from "@/api/client";

export const DEFAULT_SESSIONS_PAGE_SIZE = 20;

export function buildSessionsListUrl(
  projectId?: string | null,
  query = "",
  offset = 0,
  limit = DEFAULT_SESSIONS_PAGE_SIZE,
): string {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (projectId !== undefined) {
    const value = projectId === null ? "null" : projectId;
    params.set("project_id", value);
  }
  if (query.trim()) params.set("q", query.trim());
  if (projectId === undefined && !query.trim() && offset === 0) return "/api/sessions";
  return `/api/sessions?${params.toString()}`;
}

export function fetchSessionsList(
  projectId?: string | null,
  query = "",
  offset = 0,
  limit = DEFAULT_SESSIONS_PAGE_SIZE,
): Promise<Response> {
  return apiFetch(buildSessionsListUrl(projectId, query, offset, limit));
}

export function postCreateSession(title = "", projectId?: string | null): Promise<Response> {
  return apiFetch("/api/sessions", {
    method: "POST",
    json: { title, project_id: projectId ?? null },
  });
}

export function postForkSession(
  sourceId: string,
  throughMessageId: string,
  newSessionId: string,
  acceptLanguage: string,
): Promise<Response> {
  return apiFetch(`/api/sessions/${encodeURIComponent(sourceId)}/fork`, {
    method: "POST",
    headers: { "Accept-Language": acceptLanguage },
    json: { through_message_id: throughMessageId, new_session_id: newSessionId },
  });
}

export function patchSessionTitle(sessionId: string, title: string): Promise<Response> {
  return apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    json: { title },
  });
}

export function deleteSessionRequest(sessionId: string): Promise<Response> {
  return apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}
