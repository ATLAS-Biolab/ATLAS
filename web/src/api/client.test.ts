import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiDelete, apiFetch, apiGet, apiPatch, apiPost, buildApiUrl } from "./client";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: (method = "GET") => ({
    "Content-Type": "application/json",
    "X-Method": method,
  }),
}));

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api/client", () => {
  it("builds query URLs skipping null/undefined values", () => {
    expect(buildApiUrl("/api/items", { q: "abc", page: 2, empty: null, undef: undefined })).toBe(
      "/api/items?q=abc&page=2",
    );
    expect(buildApiUrl("/api/items?existing=1", { limit: 10 })).toBe(
      "/api/items?existing=1&limit=10",
    );
  });

  it("attaches auth headers on GET/POST/PATCH/DELETE and parses JSON", async () => {
    fetchMock.mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: true }) });
    const data = await apiGet<{ ok: boolean }>("/api/ping", { query: { v: 1 } });
    expect(data.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledWith("/api/ping?v=1", {
      headers: { "Content-Type": "application/json", "X-Method": "GET" },
    });

    await apiPost("/api/items", { name: "x" });
    expect(fetchMock).toHaveBeenLastCalledWith("/api/items", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Method": "POST" },
      body: JSON.stringify({ name: "x" }),
    });

    await apiPatch("/api/items/1", { name: "y" });
    expect(fetchMock).toHaveBeenLastCalledWith("/api/items/1", {
      method: "PATCH",
      headers: { "Content-Type": "application/json", "X-Method": "PATCH" },
      body: JSON.stringify({ name: "y" }),
    });

    await apiDelete("/api/items/1");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/items/1", {
      method: "DELETE",
      headers: { "Content-Type": "application/json", "X-Method": "DELETE" },
    });
  });

  it("strips Content-Type automatically for FormData uploads and supports auth:false", async () => {
    fetchMock.mockResolvedValue({ ok: true, status: 200 });
    const form = new FormData();
    form.append("file", new Blob(["abc"]), "a.txt");
    await apiFetch("/api/upload", { method: "POST", body: form });
    const [, init] = fetchMock.mock.calls[0]!;
    expect(init.headers).toEqual({ "X-Method": "POST" });

    await apiFetch("/api/public", { auth: false });
    expect(fetchMock).toHaveBeenLastCalledWith("/api/public");
  });

  it("sets Content-Type for auth:false JSON requests and deduplicates header overrides case-insensitively", async () => {
    fetchMock.mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: true }) });
    await apiPost("/api/public/login", { identifier: "alice" }, { auth: false });
    expect(fetchMock).toHaveBeenLastCalledWith("/api/public/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ identifier: "alice" }),
    });

    await apiFetch("/api/custom", {
      method: "POST",
      headers: { "content-type": "text/plain" },
      body: "hello",
    });
    const [, init] = fetchMock.mock.calls.at(-1)!;
    expect(init.headers).toEqual({
      "X-Method": "POST",
      "content-type": "text/plain",
    });
    expect(Object.keys(init.headers as Record<string, string>).filter((k) => k.toLowerCase() === "content-type")).toHaveLength(1);
  });

  it("throws structured ApiError on non-2xx responses", async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 403,
      statusText: "Forbidden",
      json: async () => ({ detail: { code: "quota_exceeded", message: "Storage full" } }),
    });
    await expect(apiGet("/api/protected")).rejects.toMatchObject({
      name: "ApiError",
      status: 403,
      code: "quota_exceeded",
      message: "Storage full",
    } satisfies Partial<ApiError>);
  });
});
