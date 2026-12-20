import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useSessions } from "@/composables/useSessions";
import { useAuthStore } from "@/stores/auth";

const child = { id: "web_abcdef012345", user_id: "u", project_id: null, title: "Branch",
  is_active: true, created_at: "", updated_at: "", fork_origin: {
    source_session_id: "web_012345abcdef", source_message_id: "msg_012345abcdef", source_message_index: 3,
  } };
const success = () => new Response(JSON.stringify({ session: child, created: true }), { status: 201 });

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().setSession("auth_test", "tester");
});
afterEach(() => vi.restoreAllMocks());

describe("conversation fork requests", () => {
  it("reuses the target after uncertain failure and caches a success until navigation finishes", async () => {
    const fetcher = vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(success());
    const sessions = useSessions();
    await expect(sessions.forkSession("web_012345abcdef", "msg_012345abcdef")).rejects.toThrow("offline");
    const result = await sessions.forkSession("web_012345abcdef", "msg_012345abcdef");
    const first = JSON.parse(String(fetcher.mock.calls[0][1]?.body));
    const second = JSON.parse(String(fetcher.mock.calls[1][1]?.body));
    expect(first).toEqual(second);
    expect(Object.keys(first).sort()).toEqual(["new_session_id", "through_message_id"]);
    expect(result).toEqual(child);
    expect(sessions.sessions.value).toEqual([]); // The caller updates only its active scope.
    await sessions.forkSession("web_012345abcdef", "msg_012345abcdef");
    expect(fetcher).toHaveBeenCalledTimes(2);
    sessions.finishFork("web_012345abcdef", "msg_012345abcdef");
    fetcher.mockResolvedValueOnce(success());
    await sessions.forkSession("web_012345abcdef", "msg_012345abcdef");
    expect(JSON.parse(String(fetcher.mock.calls[2][1]?.body)).new_session_id).not.toBe(first.new_session_id);
  });

  it("starts a new operation after an explicit rejection and localizes the error", async () => {
    const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(
      JSON.stringify({ detail: { code: "source_busy" } }), { status: 409 },
    )).mockResolvedValueOnce(success());
    const sessions = useSessions();
    await expect(sessions.forkSession("web_012345abcdef", "msg_012345abcdef")).rejects.toThrow();
    expect(sessions.sessions.value).toEqual([]);
    await sessions.forkSession("web_012345abcdef", "msg_012345abcdef");
    const ids = fetcher.mock.calls.map((call) => JSON.parse(String(call[1]?.body)).new_session_id);
    expect(ids[0]).not.toBe(ids[1]);
  });
});
