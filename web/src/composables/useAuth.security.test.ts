import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { resumeBrowserSession, useAuth } from "./useAuth";
import { useAuthStore } from "@/stores/auth";

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
});
afterEach(() => {
  vi.unstubAllGlobals();
});

it("accepts a completed password login and keeps credentials out of local storage", async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(
    new Response(
      JSON.stringify({
        auth_session_id: "cookie",
        csrf_token: "csrf",
        user: { id: "u1", username: "alice", role: "user" },
      }),
    ),
  );
  vi.stubGlobal("fetch", fetcher);
  await useAuth().login("alice", "secret123");
  expect(useAuthStore().authSessionId).toBe("cookie");
  expect(useAuthStore().userId).toBe("u1");
  expect(localStorage.getItem("auth_session_id")).toBeNull();
  expect(localStorage.getItem("csrf_token")).toBeNull();
  expect(fetcher.mock.calls.some((call) => String(call[0]).includes("/mfa/"))).toBe(false);
});

it("resumes browser session from /me without legacy features and clears on logout", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          user: { id: "u1", username: "alice", role: "user" },
          csrf_token: "csrf_1",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    )
    .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200 }));
  vi.stubGlobal("fetch", fetcher);

  await resumeBrowserSession();
  expect(useAuthStore().authSessionId).toBe("cookie");

  await useAuth().logout();
  expect(useAuthStore().authSessionId).toBeNull();
});
