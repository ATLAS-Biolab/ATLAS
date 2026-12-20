import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  SnapshotApiError,
  snapshotBase,
  snapshotDisplayMessages,
  useSnapshots,
} from "@/composables/useSnapshots";
import { useAuthStore } from "@/stores/auth";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

describe("useSnapshots", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useAuthStore().setSession("auth_test", "tester");
    vi.restoreAllMocks();
  });

  it("routes id and token references to separate API roots", () => {
    expect(snapshotBase({ kind: "id", id: "snap_1" })).toBe("/api/snapshots/snap_1");
    expect(snapshotBase({ kind: "token", token: "a/b" })).toBe("/api/snapshot-links/a%2Fb");
  });

  it("always creates public link snapshots and surfaces revoked status", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse({ snapshot: { id: "snap_1" }, path: "/snapshots/snap_1", token: "t", link_path: "/s/t" }),
      )
      .mockResolvedValueOnce(jsonResponse({ detail: { code: "revoked", message: "gone" } }, 410));
    const api = useSnapshots();

    const created = await api.createSnapshot({
      sessionId: "web_1",
      files: ["/workspace/a.md"],
    });
    expect(created.link_path).toBe("/s/t");
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      session_id: "web_1",
      audience: "link",
      files: ["/workspace/a.md"],
      title: null,
      turn_ids: null,
    });

    const failure = await api.loadSnapshot({ kind: "token", token: "t" }).catch((exc: unknown) => exc);
    expect(failure).toBeInstanceOf(SnapshotApiError);
    expect((failure as SnapshotApiError).status).toBe(410);
    expect((failure as SnapshotApiError).code).toBe("revoked");
  });

  it("previews turns and freezes only the ticked ones", async () => {
    const turns = [{ id: "m1", role: "user", selectable: true, messages: [] }];
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ turns }))
      .mockResolvedValueOnce(jsonResponse({ snapshot: { id: "snap_2" }, path: "/snapshots/snap_2" }));
    const api = useSnapshots();

    expect(await api.previewSnapshot("web 1")).toEqual(turns);
    await api.createSnapshot({ sessionId: "web 1", files: [], turnIds: ["m1"] });

    expect(fetchMock.mock.calls[0][0]).toBe("/api/snapshots/preview?session_id=web%201");
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body)).turn_ids).toEqual(["m1"]);
  });

  it("lists only live links of mine and deletes by id", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse({ items: [{ id: "s1", revoked_at: null }, { id: "s2", revoked_at: "2026-09-30" }] }),
      )
      .mockResolvedValueOnce(jsonResponse({ snapshot: { id: "s1" } }));
    const api = useSnapshots();

    expect((await api.listMySnapshots()).map((item) => item.id)).toEqual(["s1"]);
    await api.deleteSnapshot("s1");

    expect(fetchMock.mock.calls[0][0]).toBe("/api/snapshots?scope=mine");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/snapshots/s1");
    expect(fetchMock.mock.calls[1][1]?.method).toBe("DELETE");
  });

  it("fetches each snapshot resource once and revokes all urls on release", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () => ({ ok: true, status: 200, blob: async () => new Blob(["x"]) }) as Response,
    );
    let seq = 0;
    vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:snap/${++seq}`);
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const cache = useSnapshots().resourceCache({ kind: "token", token: "t" });

    const [first, again] = await Promise.all([cache.url("files", "f1"), cache.url("files", "f1")]);
    const image = await cache.url("attachments", "a1");

    expect(first).toBe(again);
    expect(image).not.toBe(first);
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/api/snapshot-links/t/files/f1",
      "/api/snapshot-links/t/attachments/a1",
    ]);

    cache.release();
    await Promise.resolve();
    await Promise.resolve();
    expect(revoke.mock.calls.map((call) => call[0]).sort()).toEqual([first, image].sort());
  });

  it("projects snapshot composer_mentions onto display messages for bubble file chips", () => {
    const out = snapshotDisplayMessages(
      [
        {
          id: "u1",
          message_type: "user_input",
          display_content: "Check table",
          is_error: false,
          tool_name: null,
          created_at: null,
          data: {
            composer_mentions: [
              { kind: "workspace_path", id: "/workspace/data-1.csv", label: "data-1.csv" },
            ],
          },
        },
      ],
      "snapshot:s1",
    );
    expect(out[0]?.data?.composer_mentions).toEqual([
      { kind: "workspace_path", id: "/workspace/data-1.csv", label: "data-1.csv" },
    ]);
  });
});
