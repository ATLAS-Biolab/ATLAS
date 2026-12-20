import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useSessions } from "@/composables/useSessions";
import { useAuthStore } from "@/stores/auth";

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    json: async () => body,
  } as Response;
}

describe("useSessions", () => {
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

  it("labels untitled sessions as 新会话", () => {
    const sessions = useSessions();
    expect(
      sessions.labelFor({
        id: "web_f9f2a9d54b27",
        user_id: "u",
        project_id: null,
        title: "",
        is_active: true,
        created_at: "",
        updated_at: "",
      }),
    ).toBe("新会话");
    expect(
      sessions.labelFor({
        id: "web_abc",
        user_id: "u",
        project_id: null,
        title: "  靶点调研  ",
        is_active: true,
        created_at: "",
        updated_at: "",
      }),
    ).toBe("靶点调研");
  });

  it("filters daily and project sessions via project_id", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ items: [] }));
    const sessions = useSessions();

    await sessions.refresh(null);
    await sessions.refresh("proj_123");

    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/sessions?limit=20&offset=0&project_id=null",
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/sessions?limit=20&offset=0&project_id=proj_123",
    );
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not fetch extra grant lists while searching", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonResponse({ items: [] }));
    const sessions = useSessions();

    await sessions.refresh(null, "alpha");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/sessions?limit=20&offset=0&project_id=null&q=alpha",
    );
  });

  it("creates project-scoped sessions", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({
        id: "web_123",
        user_id: "user_1",
        project_id: "proj_123",
        title: "",
        is_active: true,
        created_at: "",
        updated_at: "",
      }),
    );
    const sessions = useSessions();

    await sessions.createSession("", "proj_123");

    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({
      title: "",
      project_id: "proj_123",
    });
  });

  it("visibleSessions sorts by updated_at newest first", () => {
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "old",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
      {
        id: "web_bbbbbbbbbbbb",
        user_id: "u",
        project_id: null,
        title: "new",
        is_active: true,
        created_at: "2026-01-02T00:00:00Z",
        updated_at: "2026-07-28T00:00:00Z",
      },
      {
        id: "web_cccccccccccc",
        user_id: "u",
        project_id: null,
        title: "",
        is_active: true,
        created_at: "2026-07-29T00:00:00Z",
        updated_at: "2026-07-29T00:00:00Z",
      },
    ];
    expect(sessions.visibleSessions.value.map((s) => s.id)).toEqual([
      "web_bbbbbbbbbbbb",
      "web_aaaaaaaaaaaa",
    ]);
  });

  it("touchSession moves the chat to the front of the recency list", () => {
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "TIMP1",
        is_active: true,
        created_at: "2026-11-04T11:07:20.000Z",
        updated_at: "2026-11-04T13:23:48.000Z",
      },
      {
        id: "web_bbbbbbbbbbbb",
        user_id: "u",
        project_id: null,
        title: "ima",
        is_active: true,
        created_at: "2026-11-04T17:00:00.000Z",
        updated_at: "2026-11-04T17:10:03.000Z",
      },
    ];
    sessions.touchSession("web_aaaaaaaaaaaa", "2026-11-05T06:42:15.000Z");
    expect(sessions.visibleSessions.value.map((item) => item.id)).toEqual([
      "web_aaaaaaaaaaaa",
      "web_bbbbbbbbbbbb",
    ]);
  });

  it("syncListed applies a newer server updated_at and keeps rows past the first page", async () => {
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "TIMP1",
        is_active: true,
        created_at: "2026-11-04T11:07:20.000Z",
        updated_at: "2026-11-04T13:23:48.000Z",
      },
      {
        id: "web_cccccccccccc",
        user_id: "u",
        project_id: null,
        title: "older",
        is_active: true,
        created_at: "2026-10-01T00:00:00.000Z",
        updated_at: "2026-10-01T00:00:00.000Z",
      },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          items: [
            {
              id: "web_aaaaaaaaaaaa",
              user_id: "u",
              project_id: null,
              title: "TIMP1",
              is_active: true,
              created_at: "2026-11-04T11:07:20.000Z",
              updated_at: "2026-11-05T06:42:15.000Z",
            },
          ],
          total: 2,
        }),
      ),
    );
    await sessions.syncListed(null);
    expect(sessions.visibleSessions.value.map((item) => item.id)).toEqual([
      "web_aaaaaaaaaaaa",
      "web_cccccccccccc",
    ]);
    expect(sessions.sessions.value.find((item) => item.id === "web_aaaaaaaaaaaa")?.updated_at).toBe(
      "2026-11-05T06:42:15.000Z",
    );
  });

  it("a stale list response does not move a just-touched chat back to yesterday", async () => {
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "TIMP1",
        is_active: true,
        created_at: "2026-11-04T11:07:20.000Z",
        updated_at: "2026-11-04T13:23:48.000Z",
      },
    ];
    let resolveFetch: (value: Response) => void = () => {};
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            resolveFetch = resolve;
          }),
      ),
    );
    const pending = sessions.syncListed(null);
    sessions.touchSession("web_aaaaaaaaaaaa", "2026-11-05T06:42:15.000Z");
    resolveFetch(
      jsonResponse({
        items: [
          {
            id: "web_aaaaaaaaaaaa",
            user_id: "u",
            project_id: null,
            title: "TIMP1",
            is_active: true,
            created_at: "2026-11-04T11:07:20.000Z",
            updated_at: "2026-11-04T13:23:48.000Z",
          },
        ],
        total: 1,
      }),
    );
    await pending;
    expect(sessions.sessions.value[0]?.updated_at).toBe("2026-11-05T06:42:15.000Z");
  });

  it("visibleSessions hides untitled sessions", () => {
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-03T00:00:00Z",
      },
      {
        id: "web_cccccccccccc",
        user_id: "u",
        project_id: null,
        title: "mine",
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
    ];
    expect(sessions.visibleSessions.value.map((s) => s.id)).toEqual(["web_cccccccccccc"]);
  });

  it("loadMore offsets from the listed page", async () => {
    const page1 = {
      id: "web_aaaaaaaaaaaa",
      user_id: "u",
      project_id: null,
      title: "page1",
      is_active: true,
      created_at: "",
      updated_at: "",
    };
    const page2 = {
      id: "web_cccccccccccc",
      user_id: "u",
      project_id: null,
      title: "page2",
      is_active: true,
      created_at: "",
      updated_at: "",
    };
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: [page1], total: 2 }))
      .mockResolvedValueOnce(jsonResponse({ items: [page2], total: 2 }));
    const sessions = useSessions();

    await sessions.refresh(null);
    await sessions.loadMore(null);

    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/sessions?limit=20&offset=1&project_id=null",
    );
    expect(sessions.sessions.value.map((item) => item.id)).toEqual([
      "web_aaaaaaaaaaaa",
      "web_cccccccccccc",
    ]);
  });

  it("loadMore appends the next page until total is reached", async () => {
    const page1 = Array.from({ length: 20 }, (_, index) => ({
      id: `web_${String(index).padStart(12, "0")}`,
      user_id: "u",
      project_id: null,
      title: `chat ${index}`,
      is_active: true,
      created_at: "2026-09-17T00:00:00Z",
      updated_at: "2026-09-17T00:00:00Z",
    }));
    const page2 = [
      {
        id: "web_bbbbbbbbbbbb",
        user_id: "u",
        project_id: null,
        title: "older",
        is_active: true,
        created_at: "2026-08-01T00:00:00Z",
        updated_at: "2026-08-01T00:00:00Z",
      },
    ];
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ items: page1, total: 21 }))
      .mockResolvedValueOnce(jsonResponse({ items: page2, total: 21 }));
    const sessions = useSessions();

    await sessions.refresh(null);
    expect(sessions.hasMore.value).toBe(true);
    await sessions.loadMore(null);

    expect(sessions.sessions.value).toHaveLength(21);
    expect(sessions.hasMore.value).toBe(false);
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/sessions?limit=20&offset=20&project_id=null",
    );
  });

  it("deleteSession issues DELETE and removes the session from state", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ status: "ok" }) as unknown as Response,
    );
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_del",
        user_id: "u",
        project_id: null,
        title: "bye",
        is_active: true,
        created_at: "",
        updated_at: "",
      },
      {
        id: "web_keep",
        user_id: "u",
        project_id: null,
        title: "stay",
        is_active: true,
        created_at: "",
        updated_at: "",
      },
    ];

    const ok = await sessions.deleteSession("web_del");

    expect(ok).toBe(true);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe("/api/sessions/web_del");
    expect((init as RequestInit).method).toBe("DELETE");
    expect(sessions.sessions.value.map((s) => s.id)).toEqual(["web_keep"]);
  });

  it("renameSession patches the title and leaves updated_at alone", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ session: { title: "新名字" } }) as unknown as Response,
    );
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "旧名字",
        is_active: true,
        created_at: "2026-11-04T10:00:00Z",
        updated_at: "2026-11-04T10:00:00Z",
      },
    ];

    const next = await sessions.renameSession("web_aaaaaaaaaaaa", "  新名字  ");

    expect(next).toBe("新名字");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe("/api/sessions/web_aaaaaaaaaaaa");
    expect((init as RequestInit).method).toBe("PATCH");
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ title: "新名字" });
    expect(sessions.sessions.value[0]?.title).toBe("新名字");
    expect(sessions.sessions.value[0]?.updated_at).toBe("2026-11-04T10:00:00Z");
  });

  it("markSessionUnread flags the row without a new timestamp", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ session_id: "web_aaaaaaaaaaaa", cleared: true }) as unknown as Response,
    );
    const sessions = useSessions();
    sessions.sessions.value = [
      {
        id: "web_aaaaaaaaaaaa",
        user_id: "u",
        project_id: null,
        title: "已读",
        is_active: true,
        created_at: "2026-11-04T10:00:00Z",
        updated_at: "2026-11-04T10:00:00Z",
        activity_unseen: false,
        seen_run_id: "run-1",
      },
    ];

    expect(await sessions.markSessionUnread("web_aaaaaaaaaaaa")).toBe(true);
    expect(sessions.sessions.value[0]?.activity_unseen).toBe(true);
    expect(sessions.sessions.value[0]?.seen_run_id).toBeNull();
    expect(sessions.sessions.value[0]?.updated_at).toBe("2026-11-04T10:00:00Z");
  });
});
