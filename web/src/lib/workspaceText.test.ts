import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TEXT_FULL_MAX_BYTES,
  TEXT_HEAD_BYTES,
  decodeTextBytes,
  fetchWorkspaceText,
} from "@/lib/workspaceText";

function partial(bytes: Uint8Array, start: number, total: number): Response {
  const end = start + bytes.byteLength - 1;
  return new Response(bytes, {
    status: 206,
    headers: { "Content-Range": `bytes ${start}-${end}/${total}` },
  });
}

function rangeHeader(call: unknown[]): string | undefined {
  const init = call[1] as RequestInit | undefined;
  return (init?.headers as Record<string, string> | undefined)?.Range;
}

const base = { path: "/workspace/big.log", authToken: "tok", scope: { sessionId: "web_1" } };

afterEach(() => {
  vi.restoreAllMocks();
});

describe("fetchWorkspaceText", () => {
  it("returns small files whole from the first ranged request", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response("hello", { status: 200 }));

    const result = await fetchWorkspaceText(base);

    expect(result).toEqual({ text: "hello", truncation: null });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "/api/filesystem/raw?path=%2Fworkspace%2Fbig.log&session_id=web_1",
    );
    expect(rangeHeader(fetchMock.mock.calls[0])).toBe(`bytes=0-${TEXT_HEAD_BYTES - 1}`);
  });

  it("fetches the remainder when the file fits the full-load tier", async () => {
    const total = TEXT_HEAD_BYTES + 3;
    const head = new Uint8Array(TEXT_HEAD_BYTES).fill(0x61);
    const tail = new TextEncoder().encode("xyz");
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(partial(head, 0, total))
      .mockResolvedValueOnce(partial(tail, TEXT_HEAD_BYTES, total));

    const result = await fetchWorkspaceText(base);

    expect(rangeHeader(fetchMock.mock.calls[1])).toBe(`bytes=${TEXT_HEAD_BYTES}-`);
    expect(result.truncation).toBeNull();
    expect(result.text.length).toBe(total);
    expect(result.text.endsWith("axyz")).toBe(true);
  });

  it("keeps only the head for files above the full-load tier", async () => {
    const total = TEXT_FULL_MAX_BYTES + 1;
    const head = new Uint8Array(TEXT_HEAD_BYTES).fill(0x62);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(partial(head, 0, total));

    const result = await fetchWorkspaceText(base);

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.truncation).toEqual({ shownBytes: TEXT_HEAD_BYTES, totalBytes: total });
  });

  it("head mode never fetches the remainder; full mode sends no Range", async () => {
    const head = new Uint8Array(TEXT_HEAD_BYTES).fill(0x63);
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(partial(head, 0, TEXT_HEAD_BYTES + 10))
      .mockResolvedValueOnce(new Response("all", { status: 200 }));

    const seq = await fetchWorkspaceText({ ...base, mode: "head" });
    const full = await fetchWorkspaceText({ ...base, mode: "full" });

    expect(seq.truncation?.totalBytes).toBe(TEXT_HEAD_BYTES + 10);
    expect(full).toEqual({ text: "all", truncation: null });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(rangeHeader(fetchMock.mock.calls[1])).toBeUndefined();
  });

  it("treats 416 as an empty file and surfaces API errors with status", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(null, { status: 416 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: "file not found" }), { status: 404 }),
      );

    expect(await fetchWorkspaceText(base)).toEqual({ text: "", truncation: null });
    await expect(fetchWorkspaceText(base)).rejects.toMatchObject({
      message: "file not found",
      status: 404,
    });
  });
});

describe("decodeTextBytes", () => {
  it("strips the UTF-8 BOM", () => {
    const bytes = new Uint8Array([0xef, 0xbb, 0xbf, ...new TextEncoder().encode("a,b")]);
    expect(decodeTextBytes(bytes)).toBe("a,b");
  });

  it("drops a multi-byte character cut by the byte range", () => {
    const bytes = new TextEncoder().encode("报告");
    expect(decodeTextBytes(bytes.slice(0, 4), true)).toBe("报");
  });

  it("falls back to GB18030 for GBK-encoded CSV", () => {
    // "名称,数量" in GBK
    const gbk = new Uint8Array([0xc3, 0xfb, 0xb3, 0xc6, 0x2c, 0xca, 0xfd, 0xc1, 0xbf]);
    expect(decodeTextBytes(gbk)).toBe("名称,数量");
  });
});
