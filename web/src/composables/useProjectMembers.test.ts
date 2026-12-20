import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectApiError, useProjectMembers } from "@/composables/useProjectMembers";
import { useAuthStore } from "@/stores/auth";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

describe("useProjectMembers", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useAuthStore().setSession("auth_test", "tester");
    vi.restoreAllMocks();
  });

  it("issues a fresh reusable invite link and tracks the join mode", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse({
          token: "proj_1.abc.sig",
          path: "/invite/proj_1.abc.sig",
          expires_at: "2026-01-08T00:00:00+00:00",
          join_mode: "direct",
          ttl_days: 7,
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ join_mode: "approval", ttl_days: 7 }));
    const api = useProjectMembers();

    const link = await api.issueInviteLink("proj_1");
    expect(link.url).toBe(`${window.location.origin}/invite/proj_1.abc.sig`);
    expect(link.expires_at).toBe("2026-01-08T00:00:00+00:00");
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/projects/proj_1/invites");

    await api.updateJoinMode("proj_1", "approval");
    expect(fetchMock.mock.calls[1][1]?.method).toBe("PUT");
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      join_mode: "approval",
    });
    expect(api.inviteSettings.value).toEqual({ join_mode: "approval", ttl_days: 7 });
  });

  it("drops a handled join request and reloads members after approval", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ request: {}, member: true }))
      .mockResolvedValueOnce(jsonResponse({ items: [], my_role: "owner" }));
    const api = useProjectMembers();
    api.joinRequests.value = [
      { id: "jreq_1", status: "pending", created_at: "", user: { user_id: "u2" } },
    ];

    await api.decideJoinRequest("proj_1", "jreq_1", true);

    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/projects/proj_1/join-requests/jreq_1/approve",
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe("/api/projects/proj_1/members");
    expect(api.joinRequests.value).toEqual([]);
  });

  it("surfaces structured error codes from the publish endpoint", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ detail: { code: "conflict", message: "/shared/a.md already exists" } }, 409),
    );
    const api = useProjectMembers();

    const failure = await api
      .publishShared("proj_1", { source: "/workspace/a.md" })
      .catch((exc: unknown) => exc);

    expect(failure).toBeInstanceOf(ProjectApiError);
    expect((failure as ProjectApiError).status).toBe(409);
    expect((failure as ProjectApiError).code).toBe("conflict");
  });

  it("keeps the shared list keyed by path after publish and delete", async () => {
    const file = (path: string, version = 1) => ({
      id: path,
      path,
      version,
      sha256: "x",
      size_bytes: 1,
      created_at: "",
      updated_at: "",
      owner: { user_id: "u1" },
      published_by: { user_id: "u1" },
    });
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: [file("/shared/b.md")], project_owner_id: "u0" }))
      .mockResolvedValueOnce(jsonResponse({ file: file("/shared/a.md"), created: true }))
      .mockResolvedValueOnce(jsonResponse({ file: file("/shared/b.md", 2), created: false }))
      .mockResolvedValueOnce(jsonResponse({ deleted: true }));
    const api = useProjectMembers();

    await api.loadSharedFiles("proj_1");
    await api.publishShared("proj_1", { source: "/workspace/a.md" });
    await api.publishShared("proj_1", { source: "/workspace/b.md", overwrite: true });
    expect(api.projectOwnerId.value).toBe("u0");
    expect(api.sharedFiles.value.map((item) => [item.path, item.version])).toEqual([
      ["/shared/a.md", 1],
      ["/shared/b.md", 2],
    ]);

    await api.deleteShared("proj_1", "/shared/a.md");
    expect(api.sharedFiles.value.map((item) => item.path)).toEqual(["/shared/b.md"]);
  });

  it("requires explicit confirmation when a member is removed or leaves", async () => {
    const cleanup = { id: "job_1", kind: "member", status: "done" };
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ removed: true, cleanup }))
      .mockResolvedValueOnce(jsonResponse({ left: true, cleanup: { ...cleanup, status: "failed" } }));
    const api = useProjectMembers();
    api.members.value = [
      { user_id: "u2", username: "bob", role: "editor", added_at: "", is_me: false },
    ];

    expect((await api.removeMember("proj_1", "u2")).status).toBe("done");
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/projects/proj_1/members/u2?confirm=true");
    expect(fetchMock.mock.calls[0][1]?.method).toBe("DELETE");
    expect(api.members.value).toEqual([]);

    expect((await api.leaveProject("proj_1")).status).toBe("failed");
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({ confirm: true });
  });
});
