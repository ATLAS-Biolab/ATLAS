import { describe, expect, it } from "vitest";
import {
  UPLOAD_CHUNK_SIZE,
  UPLOAD_RETRY_DELAYS_MS,
  UploadHttpError,
  resumeKey,
  uploadFileChunked,
  type UploadTarget,
} from "@/lib/chunkedUpload";

const target: UploadTarget = { directory: "/workspace/data", sessionId: "s1" };

function memoryStorage(initial: Record<string, string> = {}) {
  const store = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
    raw: store,
  };
}

/** Minimal stand-in for /api/filesystem/uploads. `chunkFailures` scripts status codes per index. */
function fakeServer(opts: { received?: number[]; statusMissing?: boolean; chunkFailures?: Record<number, number[]> } = {}) {
  const calls: string[] = [];
  const chunks = new Map<number, { size: number; sha256: string | null }>();
  for (const index of opts.received ?? []) chunks.set(index, { size: 0, sha256: null });
  const failures = Object.fromEntries(Object.entries(opts.chunkFailures ?? {}).map(([k, v]) => [k, [...v]]));
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

  const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/init")) {
      calls.push("init");
      return json(200, { upload_id: "fresh_upload_id", path: "/workspace/data/a.bin", chunk_size: UPLOAD_CHUNK_SIZE });
    }
    if (url.endsWith("/chunk")) {
      const form = init!.body as FormData;
      const index = Number(form.get("index"));
      calls.push(`chunk:${index}`);
      const scripted = failures[index]?.shift();
      if (scripted) return json(scripted, { detail: "boom" });
      const blob = form.get("chunk") as Blob;
      chunks.set(index, { size: blob.size, sha256: (form.get("sha256") as string) ?? null });
      return json(200, { index });
    }
    if (url.endsWith("/complete")) {
      calls.push("complete");
      return json(200, { path: "/workspace/data/a.bin", size: 1 });
    }
    calls.push("status");
    if (opts.statusMissing) return json(404, { detail: "upload not found" });
    return json(200, {
      total_size: 2 * UPLOAD_CHUNK_SIZE + 10,
      chunk_size: UPLOAD_CHUNK_SIZE,
      total_chunks: 3,
      received: opts.received ?? [...chunks.keys()],
    });
  }) as typeof fetch;
  return { fetchImpl, calls, chunks };
}

const file = new File([new Uint8Array(2 * UPLOAD_CHUNK_SIZE + 10)], "a.bin", { lastModified: 1 });

function run(server: ReturnType<typeof fakeServer>, storage = memoryStorage(), extra: { delays?: number[] } = {}) {
  const progress: number[] = [];
  const promise = uploadFileChunked({
    file,
    target,
    headers: () => ({}),
    signal: new AbortController().signal,
    fetchImpl: server.fetchImpl,
    storage,
    hashChunk: async (bytes) => `h${bytes.byteLength}`,
    sleep: async (ms) => void extra.delays?.push(ms),
    onProgress: (fraction) => progress.push(fraction),
  });
  return { promise, progress, storage };
}

describe("uploadFileChunked", () => {
  it("uploads every chunk with exact lengths and checksums, then forgets the resume record", async () => {
    const server = fakeServer();
    const { promise, progress, storage } = run(server);
    await promise;
    expect(server.calls[0]).toBe("init");
    expect(server.calls.at(-1)).toBe("complete");
    expect([...server.chunks.entries()].sort(([a], [b]) => a - b)).toEqual([
      [0, { size: UPLOAD_CHUNK_SIZE, sha256: `h${UPLOAD_CHUNK_SIZE}` }],
      [1, { size: UPLOAD_CHUNK_SIZE, sha256: `h${UPLOAD_CHUNK_SIZE}` }],
      [2, { size: 10, sha256: "h10" }],
    ]);
    expect(progress.at(-1)).toBe(1);
    expect(JSON.parse(storage.raw.get("atlas.uploads.resume.v1")!)).toEqual({});
  });

  it("resumes a saved session and skips chunks the server already holds", async () => {
    const storage = memoryStorage({
      "atlas.uploads.resume.v1": JSON.stringify({
        [resumeKey(file, target)]: { uploadId: "saved_upload_id", savedAt: Date.now() },
      }),
    });
    const server = fakeServer({ received: [0, 2] });
    const { promise, progress } = run(server, storage);
    await promise;
    expect(server.calls).toEqual(["status", "chunk:1", "complete"]);
    expect(progress[0]).toBeCloseTo((UPLOAD_CHUNK_SIZE + 10) / file.size);
  });

  it("starts over when the saved session is gone", async () => {
    const storage = memoryStorage({
      "atlas.uploads.resume.v1": JSON.stringify({
        [resumeKey(file, target)]: { uploadId: "expired_upload", savedAt: Date.now() },
      }),
    });
    const server = fakeServer({ statusMissing: true });
    await run(server, storage).promise;
    expect(server.calls.slice(0, 2)).toEqual(["status", "init"]);
  });

  it("retries transient chunk failures with backoff", async () => {
    const server = fakeServer({ chunkFailures: { 1: [503, 422] } });
    const delays: number[] = [];
    await run(server, memoryStorage(), { delays }).promise;
    expect(server.calls.filter((c) => c === "chunk:1")).toHaveLength(3);
    expect(delays).toEqual(UPLOAD_RETRY_DELAYS_MS.slice(0, 2));
  });

  it("keeps received chunks after abort so choosing the file again continues", async () => {
    const storage = memoryStorage();
    const controller = new AbortController();
    const server = fakeServer();
    const inner = server.fetchImpl;
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const res = await inner(input, init);
      if (String(input).endsWith("/chunk")) controller.abort();
      return res;
    }) as typeof fetch;
    const error = await uploadFileChunked({
      file,
      target,
      headers: () => ({}),
      signal: controller.signal,
      fetchImpl,
      storage,
      hashChunk: async (bytes) => `h${bytes.byteLength}`,
      sleep: async () => undefined,
    }).catch((exc: unknown) => exc);
    expect(error).toBeInstanceOf(DOMException);
    expect((error as DOMException).name).toBe("AbortError");
    const saved = JSON.parse(storage.raw.get("atlas.uploads.resume.v1")!) as Record<
      string,
      { uploadId: string }
    >;
    expect(saved[resumeKey(file, target)]?.uploadId).toBe("fresh_upload_id");
    const already = new Set(server.chunks.keys());
    expect(already.size).toBeGreaterThan(0);

    server.calls.length = 0;
    await uploadFileChunked({
      file,
      target,
      headers: () => ({}),
      signal: new AbortController().signal,
      fetchImpl: server.fetchImpl,
      storage,
      hashChunk: async (bytes) => `h${bytes.byteLength}`,
      sleep: async () => undefined,
    });
    expect(server.calls[0]).toBe("status");
    expect(server.calls).not.toContain("init");
    for (const index of already) expect(server.calls).not.toContain(`chunk:${index}`);
    expect(server.calls.at(-1)).toBe("complete");
  });

  it("fails fast on client errors and keeps the session for a later resume", async () => {
    const server = fakeServer({ chunkFailures: { 0: [400] } });
    const { promise, storage } = run(server);
    const error = await promise.catch((exc: unknown) => exc);
    expect(error).toBeInstanceOf(UploadHttpError);
    expect((error as UploadHttpError).stage).toBe("chunk");
    expect(server.calls.filter((c) => c === "chunk:0")).toHaveLength(1);
    expect(server.calls).not.toContain("complete");
    const saved = JSON.parse(storage.raw.get("atlas.uploads.resume.v1")!);
    expect(saved[resumeKey(file, target)].uploadId).toBe("fresh_upload_id");
  });

  it("uses the optional filename override for init, resume key, and final path", async () => {
    const initPayloads: Array<Record<string, unknown>> = [];
    const fetchImpl = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/init")) {
        initPayloads.push(JSON.parse(String(init?.body || "{}")) as Record<string, unknown>);
        return new Response(JSON.stringify({ upload_id: "override_id" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/chunk")) {
        const form = init?.body as FormData;
        const part = form.get("chunk") as File;
        expect(part.name).toBe("chunk");
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/complete")) {
        return new Response(JSON.stringify({ path: "/workspace/data-1.csv", size: 12 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      throw new Error(`unexpected url: ${url}`);
    }) as typeof fetch;

    const file = new File([new Uint8Array(12)], "data.csv");
    const uploadTarget = { directory: "/workspace", sessionId: "s1" };
    const storage = memoryStorage();

    const result = await uploadFileChunked({
      file,
      filename: "data-1.csv",
      target: uploadTarget,
      headers: () => ({}),
      signal: new AbortController().signal,
      fetchImpl,
      storage,
      hashChunk: async () => "abc",
    });

    expect(initPayloads).toHaveLength(1);
    expect(initPayloads[0]?.filename).toBe("data-1.csv");
    expect(result.path).toBe("/workspace/data-1.csv");
    expect(resumeKey(file, uploadTarget, undefined, "data-1.csv")).toContain("/workspace/data-1.csv");
  });
});
