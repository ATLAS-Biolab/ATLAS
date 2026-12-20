import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { resolveFileScope, resolveChatIndexId, useFilePreview } from "@/composables/useFilePreview";
import { useAuthStore } from "@/stores/auth";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((innerResolve) => {
    resolve = innerResolve;
  });
  return { promise, resolve };
}

function response(text: string): Response {
  return new Response(text, { status: 200 });
}

describe("useFilePreview", () => {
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

  it("keeps the newest preview when older requests finish later", async () => {
    const first = deferred<Response>();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce(response("new file"));
    const preview = useFilePreview();

    const firstLoad = preview.loadPreview("/workspace/a.txt");
    await preview.loadPreview("/workspace/b.txt");
    first.resolve(response("old file"));
    await firstLoad;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(preview.previewPath.value).toBe("/workspace/b.txt");
    expect(preview.previewContent.value).toBe("new file");
    expect(preview.loading.value).toBe(false);
  });

  it("reads source bytes from /raw with project or session scope", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => response("ok"));
    const preview = useFilePreview();

    await preview.loadPreview("/workspace/a.txt", { projectId: "proj_123" });
    await preview.loadPreview("/workspace/b.txt", { sessionId: "web_123" });

    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/filesystem/raw?path=%2Fworkspace%2Fa.txt&project_id=proj_123",
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "/api/filesystem/raw?path=%2Fworkspace%2Fb.txt&session_id=web_123",
    );
    expect(preview.previewContent.value).toBe("ok");
    expect(preview.previewTruncation.value).toBeNull();
  });

  it("skips text preview fetch for archives and other binary kinds", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(response("should-not-run"));
    const preview = useFilePreview();

    await preview.loadPreview("/workspace/bundle.zip");
    await preview.loadPreview("/workspace/log.gz");
    await preview.loadPreview("/workspace/scan.tif");

    expect(fetchMock).not.toHaveBeenCalled();
    expect(preview.previewPath.value).toBe("/workspace/scan.tif");
    expect(preview.previewContent.value).toBe("");
    expect(preview.loading.value).toBe(false);
    expect(preview.error.value).toBe("");
  });

  it("clears reveal highlight when opening a different preview file", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(response("ok"));
    const preview = useFilePreview();

    preview.setRevealPath("/workspace/a.py");
    expect(preview.revealPath.value).toBe("/workspace/a.py");

    await preview.loadPreview("/workspace/b.py");
    expect(preview.previewPath.value).toBe("/workspace/b.py");
    expect(preview.revealPath.value).toBeNull();
  });

  it("auto-expires reveal highlight after a short flash", () => {
    vi.useFakeTimers();
    const preview = useFilePreview();
    preview.setRevealPath("/workspace/locate.py");
    expect(preview.revealPath.value).toBe("/workspace/locate.py");
    vi.advanceTimersByTime(2000);
    expect(preview.revealPath.value).toBeNull();
    vi.useRealTimers();
  });
});

describe("resolveFileScope", () => {
  it("uses project_id and drops session_id for project workspaces", () => {
    expect(
      resolveFileScope({
        projectId: "proj_1",
        sessionId: "web_project_session",
        bootstrapping: true,
      }),
    ).toEqual({ projectId: "proj_1", sessionId: null });
  });

  it("does not send a stale session_id while bootstrap is in flight", () => {
    expect(
      resolveFileScope({
        projectId: null,
        sessionId: "web_stale",
        bootstrapping: true,
      }),
    ).toEqual({ projectId: null, sessionId: null });
  });

  it("uses daily session_id after bootstrap", () => {
    expect(
      resolveFileScope({
        projectId: null,
        sessionId: "web_daily",
        bootstrapping: false,
      }),
    ).toEqual({ projectId: null, sessionId: "web_daily" });
  });
});

describe("resolveChatIndexId", () => {
  it("keeps the chat session id inside a project workspace", () => {
    expect(
      resolveFileScope({
        projectId: "proj_1",
        sessionId: "web_project_session",
      }),
    ).toEqual({ projectId: "proj_1", sessionId: null });
    expect(
      resolveChatIndexId({
        sessionId: "web_project_session",
      }),
    ).toBe("web_project_session");
  });

  it("does not send a stale session id while bootstrap is in flight", () => {
    expect(resolveChatIndexId({ sessionId: null, bootstrapping: true })).toBeNull();
    expect(resolveChatIndexId({ sessionId: "web_ready", bootstrapping: true })).toBe("web_ready");
  });
});
