import { apiFetch } from "@/api/client";
import type { ProjectListScope } from "@/types/project";

export const DEFAULT_PROJECTS_PAGE_SIZE = 20;

export function buildProjectsListUrl(
  query = "",
  offset = 0,
  limit = DEFAULT_PROJECTS_PAGE_SIZE,
  scope: ProjectListScope = "all",
): string {
  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (query.trim()) params.set("q", query.trim());
  if (scope !== "all") params.set("scope", scope);
  return `/api/projects?${params.toString()}`;
}

export function fetchProjectsList(
  query = "",
  offset = 0,
  limit = DEFAULT_PROJECTS_PAGE_SIZE,
  scope: ProjectListScope = "all",
): Promise<Response> {
  return apiFetch(buildProjectsListUrl(query, offset, limit, scope));
}

export function fetchProjectDetail(projectId: string): Promise<Response> {
  return apiFetch(`/api/projects/${encodeURIComponent(projectId)}`);
}

export function postCreateProject(name: string, description = ""): Promise<Response> {
  return apiFetch("/api/projects", { method: "POST", json: { name, description } });
}

export function putUpdateProject(
  projectId: string,
  payload: { name?: string; description?: string },
): Promise<Response> {
  return apiFetch(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "PUT",
    json: payload,
  });
}

export function deleteProjectRequest(projectId: string, confirmName: string): Promise<Response> {
  const params = new URLSearchParams({ confirm_name: confirmName });
  return apiFetch(`/api/projects/${encodeURIComponent(projectId)}?${params.toString()}`, {
    method: "DELETE",
  });
}

export function fetchProjectTasks(projectId: string): Promise<Response> {
  return apiFetch(`/api/projects/${encodeURIComponent(projectId)}/tasks`);
}
