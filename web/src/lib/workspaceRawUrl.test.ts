import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearMintedRawUrls,
  mintRawUrlGet,
  mintRawUrlPost,
  RawUrlMintError,
} from "@/lib/workspaceRawUrl";

function minted(url: string, ttlSeconds: number): Response {
  const expires_at = Math.floor(Date.now() / 1000) + ttlSeconds;
  return new Response(JSON.stringify({ url, expires_at }), { status: 200 });
}

const opts = { path: "/workspace/deck.pptx", authToken: "tok", sessionId: "web_1" };

beforeEach(() => clearMintedRawUrls());
afterEach(() => vi.restoreAllMocks());

describe("raw URL minting", () => {
  it("reuses a minted URL so the browser cache key stays stable", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => minted("/api/filesystem/raw?t=1", 3600));

    expect(await mintRawUrlPost(opts)).toBe("/api/filesystem/raw?t=1");
    expect(await mintRawUrlPost(opts)).toBe("/api/filesystem/raw?t=1");
    expect(await mintRawUrlGet(opts)).toBe("/api/filesystem/raw?t=1");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("mints again near expiry and per scope / download flag", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(minted("/a", 60))
      .mockResolvedValueOnce(minted("/b", 3600))
      .mockResolvedValueOnce(minted("/c", 3600))
      .mockResolvedValueOnce(minted("/d", 3600));

    expect(await mintRawUrlPost(opts)).toBe("/a");
    expect(await mintRawUrlPost(opts)).toBe("/b");
    expect(await mintRawUrlPost({ ...opts, sessionId: "web_2" })).toBe("/c");
    expect(await mintRawUrlPost({ ...opts, download: true })).toBe("/d");
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("forwards expected_sha256 without reusing stale cache and exposes 409 file_modified", async () => {
    const sha = "a".repeat(64);
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(minted(`/api/filesystem/raw?expected_sha256=${sha}`, 3600))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: { code: "file_modified", message: "changed" } }), {
          status: 409,
          headers: { "Content-Type": "application/json" },
        }),
      );

    const first = await mintRawUrlGet({ ...opts, expectedSha256: sha });
    expect(first).toContain(`expected_sha256=${sha}`);
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(`expected_sha256=${sha}`);

    await expect(mintRawUrlGet({ ...opts, expectedSha256: sha })).rejects.toMatchObject({
      name: "RawUrlMintError",
      status: 409,
      code: "file_modified",
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(new RawUrlMintError("x", 409, "file_modified").code).toBe("file_modified");
  });
});
