import { beforeEach, describe, expect, it, vi } from "vitest";
import { UploadHttpError, type UploadTarget } from "@/lib/chunkedUpload";
import {
  COMPOSER_UPLOAD_DIR,
  isImageFile,
  resolveUniqueUploadName,
  useComposerWorkspaceFiles,
  type DirectoryEntryInfo,
  type WorkspaceFileUploadParams,
} from "./useComposerWorkspaceFiles";

function makeFile(name: string, content = "a,b\n1,2\n", type = "text/csv"): File {
  return new File([content], name, { type });
}

beforeEach(() => {
  const g = globalThis as unknown as { URL: typeof URL };
  g.URL.createObjectURL = vi.fn(() => "blob:composer-preview");
  g.URL.revokeObjectURL = vi.fn();
});

describe("resolveUniqueUploadName", () => {
  it("keeps the original filename when there is no collision", () => {
    expect(resolveUniqueUploadName("data.csv", new Set(["other.csv"]))).toBe("data.csv");
  });

  it("appends -1, -2 suffixes when the filename collides", () => {
    expect(resolveUniqueUploadName("data.csv", new Set(["data.csv"]))).toBe("data-1.csv");
    expect(resolveUniqueUploadName("data.csv", new Set(["data.csv", "data-1.csv"]))).toBe(
      "data-2.csv",
    );
  });

  it("matches existing names case-insensitively", () => {
    expect(resolveUniqueUploadName("data.csv", new Set(["DATA.CSV"]))).toBe("data-1.csv");
  });

  it("preserves compound scientific and archive extensions", () => {
    expect(resolveUniqueUploadName("ligands.sdf.gz", new Set(["ligands.sdf.gz"]))).toBe(
      "ligands-1.sdf.gz",
    );
    expect(resolveUniqueUploadName("archive.tar.gz", new Set(["archive.tar.gz"]))).toBe(
      "archive-1.tar.gz",
    );
  });

  it("handles extensionless files, dotfiles, and unsafe names", () => {
    expect(resolveUniqueUploadName("Makefile", new Set(["Makefile"]))).toBe("Makefile-1");
    expect(resolveUniqueUploadName(".env", new Set([".env"]))).toBe(".env-1");
    expect(resolveUniqueUploadName("nested/dir/report.pdf", new Set())).toBe("report.pdf");
    expect(resolveUniqueUploadName(".memory", new Set())).toBe("file");
    expect(resolveUniqueUploadName("..", new Set())).toBe("file");
  });

  it("clamps overlong UTF-8 filenames within 255 bytes before and after deduplication", () => {
    const encoder = new TextEncoder();
    const byteLen = (value: string) => encoder.encode(value).length;

    const longCjkA = `${"非胆汁酸FXR激动剂临床前研究文献".repeat(8)}-正文.pdf`;
    const longCjkB = `${"非胆汁酸FXR激动剂临床前研究文献".repeat(8)}-补充.pdf`;
    expect(byteLen(longCjkA)).toBeGreaterThan(255);

    const firstA = resolveUniqueUploadName(longCjkA, new Set());
    const firstB = resolveUniqueUploadName(longCjkB, new Set());
    expect(byteLen(firstA)).toBeLessThanOrEqual(255);
    expect(byteLen(firstB)).toBeLessThanOrEqual(255);
    expect(firstA.endsWith(".pdf")).toBe(true);
    expect(firstB.endsWith(".pdf")).toBe(true);
    expect(firstA).not.toBe(firstB);

    const secondA = resolveUniqueUploadName(longCjkA, new Set([firstA]));
    expect(secondA).not.toBe(firstA);
    expect(secondA.endsWith("-1.pdf")).toBe(true);
    expect(byteLen(secondA)).toBeLessThanOrEqual(255);

    const exact254 = `${"a".repeat(250)}.pdf`;
    expect(byteLen(exact254)).toBe(254);
    expect(resolveUniqueUploadName(exact254, new Set())).toBe(exact254);
    const deduped254 = resolveUniqueUploadName(exact254, new Set([exact254]));
    expect(deduped254).not.toBe(exact254);
    expect(deduped254.endsWith("-1.pdf")).toBe(true);
    expect(byteLen(deduped254)).toBeLessThanOrEqual(255);
  });
});

describe("useComposerWorkspaceFiles", () => {
  it("reuses pre-existing /workspace/attachments directory, deduplicates names, and serializes unified attachments", async () => {
    const uploadedPaths: string[] = [];
    const seenParams: Array<{ filename: string; target: UploadTarget }> = [];
    const deleted: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ projectId: "p1", sessionId: "s1" }),
      listEntries: async (_scope, dir): Promise<DirectoryEntryInfo[]> => {
        if (dir === "/workspace") return [{ name: "attachments", isDir: true }];
        if (dir === COMPOSER_UPLOAD_DIR) return [{ name: "data.csv", isDir: false }];
        return [];
      },
      upload: async (params: WorkspaceFileUploadParams) => {
        seenParams.push({ filename: params.filename, target: params.target });
        params.onProgress(0.5);
        params.onProgress(1);
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
      deletePath: async (_scope, path) => {
        deleted.push(path);
      },
      onUploaded: (path) => uploadedPaths.push(path),
    });

    await api.addFiles([
      makeFile("data.csv"),
      makeFile("plot.png", "pngbytes", "image/png"),
    ]);

    expect(seenParams).toEqual([
      {
        filename: "data-1.csv",
        target: { directory: "/workspace/attachments", projectId: "p1", sessionId: null },
      },
      {
        filename: "plot.png",
        target: { directory: "/workspace/attachments", projectId: "p1", sessionId: null },
      },
    ]);
    expect(uploadedPaths).toEqual([
      "/workspace/attachments/data-1.csv",
      "/workspace/attachments/plot.png",
    ]);
    expect(api.hasReadyFiles.value).toBe(true);
    expect(api.isUploading.value).toBe(false);
    expect(api.files.value[1]?.kind).toBe("image");
    expect(api.files.value[1]?.previewUrl).toBe("blob:composer-preview");
    expect(api.serializeAttachments()).toEqual([
      {
        path: "/workspace/attachments/data-1.csv",
        name: "data-1.csv",
        mime_type: "text/csv",
        size: 8,
        kind: "file",
      },
      {
        path: "/workspace/attachments/plot.png",
        name: "plot.png",
        mime_type: "image/png",
        size: 8,
        kind: "image",
      },
    ]);

    // Removing unsent files deletes ONLY the uploaded file, NEVER the user's pre-existing attachments/ dir.
    api.remove(api.files.value[0]!.key);
    api.remove(api.files.value[0]!.key);
    await Promise.resolve();
    await Promise.resolve();
    expect(deleted).toEqual(["/workspace/attachments/data-1.csv", "/workspace/attachments/plot.png"]);
  });

  it("cleans up lazy-created /workspace/attachments dir when removing the sole unsent upload", async () => {
    const deleted: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => ({
        path: `${params.target.directory}/${params.filename}`,
        size: params.file.size,
      }),
      deletePath: async (_scope, path) => {
        deleted.push(path);
      },
    });

    await api.addFiles([makeFile("temp.png", "png", "image/png")]);
    api.remove(api.files.value[0]!.key);
    await vi.waitFor(() => {
      expect(deleted).toEqual(["/workspace/attachments/temp.png", "/workspace/attachments"]);
    });
  });

  it("falls back to /workspace/attachments-1 when /workspace/attachments is an existing regular file", async () => {
    const seenDirs: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async (_scope, dir) => {
        if (dir === "/workspace") return [{ name: "attachments", isDir: false }];
        return [];
      },
      upload: async (params) => {
        seenDirs.push(params.target.directory);
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
    });

    await api.addFiles([makeFile("chart.png", "png", "image/png")]);
    expect(seenDirs).toEqual(["/workspace/attachments-1"]);
    expect(api.serializeAttachments()[0]?.path).toBe("/workspace/attachments-1/chart.png");
  });

  it("retries automatically into /workspace/attachments-1 on concurrent 409 upload_dir_conflict", async () => {
    const seenDirs: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => {
        seenDirs.push(params.target.directory);
        if (params.target.directory === "/workspace/attachments") {
          throw new UploadHttpError("init", 409, {
            code: "upload_dir_conflict",
            path: "/workspace/attachments",
          });
        }
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
    });

    await api.addFiles([makeFile("race.png", "png", "image/png")]);
    expect(seenDirs).toEqual(["/workspace/attachments", "/workspace/attachments-1"]);
    expect(api.files.value[0]?.status).toBe("ready");
    expect(api.files.value[0]?.path).toBe("/workspace/attachments-1/race.png");
  });

  it("refuses to upload when neither projectId nor sessionId is available", async () => {
    const errors: string[] = [];
    const upload = vi.fn();
    const api = useComposerWorkspaceFiles({
      scope: () => ({ projectId: null, sessionId: null }),
      upload,
      onError: (msg) => errors.push(msg),
    });

    await api.addFiles([makeFile("notes.txt", "hi", "text/plain")]);
    expect(upload).not.toHaveBeenCalled();
    expect(api.files.value).toEqual([]);
    expect(errors).toHaveLength(1);
  });

  it("aborts and cancels server staging when removing an in-flight upload", async () => {
    const cancelled: string[] = [];
    let aborted = false;
    let releaseUpload!: () => void;
    const uploadStarted = new Promise<void>((resolve) => {
      releaseUpload = resolve;
    });

    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => {
        params.onSession("upload_session_123");
        releaseUpload();
        return new Promise((_resolve, reject) => {
          params.signal.addEventListener("abort", () => {
            aborted = true;
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      },
      cancel: async (uploadId) => {
        cancelled.push(uploadId);
      },
    });

    const pending = api.addFiles([makeFile("big.sdf", "sdf", "chemical/x-mdl-sdfile")]);
    await uploadStarted;
    expect(api.isUploading.value).toBe(true);

    api.remove(api.files.value[0]!.key);
    await pending;

    expect(aborted).toBe(true);
    expect(cancelled).toEqual(["upload_session_123"]);
    expect(api.files.value).toEqual([]);
    expect(api.isUploading.value).toBe(false);
  });

  it("surfaces 507 quota errors and supports retrying failed uploads", async () => {
    const errors: string[] = [];
    let attempt = 0;
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => {
        attempt += 1;
        if (attempt === 1) {
          throw new UploadHttpError("init", 507, {
            code: "quota_exceeded",
            used_bytes: 1024 ** 3,
            quota_bytes: 1024 ** 3,
          });
        }
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
      onError: (msg) => errors.push(msg),
    });

    await api.addFiles([makeFile("table.csv")]);
    expect(api.hasFailed.value).toBe(true);
    expect(api.files.value[0]?.status).toBe("failed");
    expect(errors[0]).toContain("table.csv");

    await api.retry(api.files.value[0]!.key);
    expect(api.hasFailed.value).toBe(false);
    expect(api.files.value[0]?.status).toBe("ready");
    expect(api.serializeAttachments()).toEqual([
      {
        path: "/workspace/attachments/table.csv",
        name: "table.csv",
        mime_type: "text/csv",
        size: 8,
        kind: "file",
      },
    ]);
  });

  it("cancels and discards stale uploads across session switches", async () => {
    const cancelled: string[] = [];
    let finishList!: (items: DirectoryEntryInfo[]) => void;
    const upload = vi.fn();

    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: () =>
        new Promise((resolve) => {
          finishList = resolve;
        }),
      upload,
      cancel: async (id) => {
        cancelled.push(id);
      },
    });

    const addPromise = api.addFiles([makeFile("stale.csv")]);
    await Promise.resolve();
    api.clear({ cancelInFlight: true });
    finishList([]);
    await addPromise;

    expect(upload).not.toHaveBeenCalled();
    expect(api.files.value).toEqual([]);
    expect(cancelled).toEqual([]);
  });

  it("serializes planning across concurrent addFiles calls so rapid same-name drops do not collide", async () => {
    let listCalls = 0;
    let releaseFirstList!: (items: DirectoryEntryInfo[]) => void;
    const uploadedNames: string[] = [];

    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: () => {
        listCalls += 1;
        if (listCalls === 1) {
          return new Promise<DirectoryEntryInfo[]>((resolve) => {
            releaseFirstList = resolve;
          });
        }
        return Promise.resolve([]);
      },
      upload: async (params) => {
        uploadedNames.push(params.filename);
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
    });

    const first = api.addFiles([makeFile("data.csv")]);
    const second = api.addFiles([makeFile("data.csv")]);
    await Promise.resolve();
    releaseFirstList([]);
    await Promise.all([first, second]);

    expect(uploadedNames.sort()).toEqual(["data-1.csv", "data.csv"]);
  });

  it("aborts upload instead of overwriting when directory listing fails", async () => {
    const errors: string[] = [];
    const upload = vi.fn();
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => {
        throw new Error("HTTP 500");
      },
      upload,
      onError: (msg) => errors.push(msg),
    });

    await api.addFiles([makeFile("data.csv")]);
    expect(upload).not.toHaveBeenCalled();
    expect(api.files.value).toEqual([]);
    expect(errors).toHaveLength(1);
  });

  it("cancels the server staging uploadId when removing a failed upload", async () => {
    const cancelled: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => {
        params.onSession("up_failed_1");
        throw new Error("network boom");
      },
      cancel: async (id) => {
        cancelled.push(id);
      },
    });

    await api.addFiles([makeFile("broken.csv")]);
    expect(api.hasFailed.value).toBe(true);
    api.remove(api.files.value[0]!.key);
    expect(cancelled).toEqual(["up_failed_1"]);
  });

  it("only classifies PNG/JPEG/WebP/GIF as previewable images and names anonymous image blobs", async () => {
    expect(isImageFile(makeFile("a.png", "x", "image/png"))).toBe(true);
    expect(isImageFile(makeFile("a.webp", "x", "image/webp"))).toBe(true);
    expect(isImageFile(makeFile("a.png", "x", "application/octet-stream"))).toBe(true);
    expect(isImageFile(makeFile("scan.tiff", "x", "image/tiff"))).toBe(false);
    expect(isImageFile(makeFile("icon.svg", "x", "image/svg+xml"))).toBe(false);
    expect(isImageFile(makeFile("raw.bmp", "x", "image/bmp"))).toBe(false);

    const seenNames: string[] = [];
    const api = useComposerWorkspaceFiles({
      scope: () => ({ sessionId: "s1" }),
      listEntries: async () => [],
      upload: async (params) => {
        seenNames.push(params.filename);
        return { path: `${params.target.directory}/${params.filename}`, size: params.file.size };
      },
    });

    await api.addFiles([
      new File(["png"], "", { type: "image/png" }),
      new File(["tiff"], "slide.tiff", { type: "image/tiff" }),
    ]);

    expect(seenNames).toEqual(["image.png", "slide.tiff"]);
    expect(api.files.value[0]?.kind).toBe("image");
    expect(api.files.value[0]?.previewUrl).toBe("blob:composer-preview");
    expect(api.files.value[1]?.kind).toBe("file");
    expect(api.files.value[1]?.previewUrl).toBeNull();
  });
});
