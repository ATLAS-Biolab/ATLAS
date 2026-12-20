import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { listProjectsPage, projectCanWrite, useProjects } from "@/composables/useProjects";
import type { ProjectItem } from "@/types/project";
import { useAuthStore } from "@/stores/auth";

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    json: async () => body,
  } as Response;
}

describe("useProjects", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    const memory = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => memory.get(key) ?? null,
      setItem: (key: string, value: string) => {
        memory.set(key, value);
      },
      removeItem: (key: string) => {
        memory.delete(key);
      },
      clear: () => memory.clear(),
    });
    setActivePinia(createPinia());
    useAuthStore().setSession("auth_test", "tester");
  });

  it("loads projects by search query and offset", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: [{ id: "proj_1" }], total: 2 }))
      .mockResolvedValueOnce(jsonResponse({ items: [{ id: "proj_2" }], total: 2 }));
    const projects = useProjects();

    await projects.refreshProjects("alpha");
    await projects.loadMoreProjects("alpha");

    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/projects?limit=20&offset=0&q=alpha",
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/projects?limit=20&offset=1&q=alpha",
    );
    expect(projects.total.value).toBe(2);
    expect(projects.projects.value.map((item) => item.id)).toEqual(["proj_1", "proj_2"]);
  });

  it("replaces the current page when fetching by page", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: [{ id: "proj_1" }], total: 25 }))
      .mockResolvedValueOnce(jsonResponse({ items: [{ id: "proj_11" }], total: 25 }));
    const projects = useProjects();

    await projects.fetchProjectsPage(1, 10, "alpha");
    await projects.fetchProjectsPage(2, 10, "alpha");

    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/projects?limit=10&offset=0&q=alpha",
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/projects?limit=10&offset=10&q=alpha",
    );
    expect(projects.total.value).toBe(25);
    expect(projects.projects.value.map((item) => item.id)).toEqual(["proj_11"]);
  });

  it("pages the project list without share filters", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: [{ id: "proj_2" }], total: 3 }));
    const result = await listProjectsPage(2, 10, "lab");
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/projects?limit=10&offset=10&q=lab",
    );
    expect(result.items.map((item) => item.id)).toEqual(["proj_2"]);
    expect(result.total).toBe(3);
  });

  it("preserves enriched activity and member fields on updateProject", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse({
          items: [
            {
              id: "proj_1",
              name: "Old Name",
              slug: "old-1",
              owner_id: "u1",
              created_at: "2026-01-01T00:00:00+00:00",
              updated_at: "2026-01-01T00:00:00+00:00",
              member_count: 2,
              members_preview: [{ user_id: "u1", username: "a" }],
              last_activity_at: "2026-06-15T10:30:00+00:00",
              last_task_completed_at: "2026-06-15T10:30:00+00:00",
              last_session_updated_at: "2026-06-15T10:30:00+00:00",
            },
          ],
          total: 1,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          project: {
            id: "proj_1",
            name: "New Name",
            slug: "old-1",
            owner_id: "u1",
            created_at: "2026-01-01T00:00:00+00:00",
            updated_at: "2026-06-15T11:00:00+00:00",
          },
        }),
      );
    const projects = useProjects();
    await projects.refreshProjects();
    await projects.updateProject("proj_1", { name: "New Name" });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(projects.projects.value[0].name).toBe("New Name");
    expect(projects.projects.value[0].member_count).toBe(2);
    expect(projects.projects.value[0].last_task_completed_at).toBe("2026-06-15T10:30:00+00:00");
    expect(projects.projects.value[0].last_session_updated_at).toBe("2026-06-15T10:30:00+00:00");
  });
});

describe("project permission helpers", () => {
  const project = (partial: Partial<ProjectItem>): ProjectItem => ({
    id: "proj_1",
    name: "Lab",
    slug: "lab",
    owner_id: "ada",
    created_at: "",
    updated_at: "",
    ...partial,
  });

  it("treats listed owner/member projects as writable", () => {
    expect(projectCanWrite(project({}))).toBe(true);
    expect(projectCanWrite(null)).toBe(false);
    expect(projectCanWrite(undefined)).toBe(false);
  });
});
