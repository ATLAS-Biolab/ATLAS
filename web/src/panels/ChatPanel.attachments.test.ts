import { createPinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComposerContext } from "@/composables/useComposerContext";
import { attachChemStructureToComposer } from "@/composables/useComposerInsert";
import type { WorkspaceAttachmentRef } from "@/composables/useComposerWorkspaceFiles";
import { toastItems, useToast } from "@/composables/useToast";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const originalFetch = globalThis.fetch;

function clearToasts() {
  const toast = useToast();
  for (const item of [...toastItems()]) toast.dismiss(item.id);
}

beforeEach(() => {
  clearToasts();
  const g = globalThis as unknown as { URL: typeof URL };
  g.URL.createObjectURL = vi.fn(() => "blob:composer-preview");
  g.URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  clearToasts();
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  globalThis.fetch = originalFetch;
  vi.restoreAllMocks();
});

async function flush() {
  for (let i = 0; i < 6; i += 1) {
    await Promise.resolve();
    await nextTick();
  }
}

describe("ChatPanel unified workspace attachments", () => {
  it("uploads both images and files to /workspace/attachments via chunked API and emits unified attachments", async () => {
    const initBodies: Array<Record<string, unknown>> = [];
    const uploadNames = new Map<string, string>();
    const uploadedEvents: string[] = [];
    const sentPayloads: Array<{
      context: ComposerContext;
      attachments: WorkspaceAttachmentRef[];
      text?: string;
    }> = [];
    let uploadSeq = 0;

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/list")) {
        if (url.includes("path=%2Fworkspace%2Fattachments")) {
          return new Response(JSON.stringify({ items: [{ name: "data.csv", is_dir: false }] }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(JSON.stringify({ items: [{ name: "attachments", is_dir: true }] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/init") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        initBodies.push(body);
        const id = `up_composer_${++uploadSeq}`;
        uploadNames.set(id, String(body.filename || "file"));
        return new Response(JSON.stringify({ upload_id: id }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/chunk") {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/complete") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        const filename = uploadNames.get(String(body.upload_id)) || "file";
        return new Response(
          JSON.stringify({ path: `/workspace/attachments/${filename}`, size: 9, ok: true }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`unexpected fetch to ${url}`);
    }) as typeof fetch;

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "帮我分析",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_1",
          projectId: null,
          composerEnabled: true,
          onSend: (
            context: ComposerContext,
            attachments: WorkspaceAttachmentRef[],
            text?: string,
          ) => {
            sentPayloads.push({ context, attachments, text });
          },
          onWorkspaceFileUploaded: (path: string) => {
            uploadedEvents.push(path);
          },
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    // 1. Attachment button uses paperclip icon and file input accepts any file type.
    const fileInput = root.querySelector<HTMLInputElement>("input.attachment-input");
    expect(fileInput).not.toBeNull();
    expect(fileInput?.getAttribute("accept")).toBeNull();
    const attachIcon = root.querySelector(".action-btn--ghost svg.action-ic--attach");
    expect(attachIcon).not.toBeNull();

    // 2. Pick mixed files (PNG + colliding CSV) -> BOTH go to /workspace/attachments!
    const png = new File([new Uint8Array([1, 2, 3, 4])], "plot.png", { type: "image/png" });
    const csv = new File(["a,b\n1,2\n"], "data.csv", { type: "text/csv" });
    Object.defineProperty(fileInput!, "files", {
      value: [png, csv],
      configurable: true,
    });
    fileInput!.dispatchEvent(new Event("change"));
    await vi.waitFor(() => {
      expect(uploadedEvents).toHaveLength(2);
    });
    await flush();

    expect(initBodies).toHaveLength(2);
    expect(initBodies.map((b) => [b.directory, b.filename])).toEqual([
      ["/workspace/attachments", "plot.png"],
      ["/workspace/attachments", "data-1.csv"],
    ]);
    expect(root.querySelectorAll(".attachment-chip")).toHaveLength(1);
    expect(root.querySelector(".attachment-file-name")?.textContent).toBe("data-1.csv");

    // 3. Click send -> emits unified attachments; does NOT duplicate into context.mentions.
    const sendBtn = root.querySelector<HTMLButtonElement>(
      "button.action-btn:not(.action-btn--ghost)",
    );
    expect(sendBtn?.disabled).toBe(false);
    sendBtn?.click();
    await vi.waitFor(() => {
      expect(sentPayloads).toHaveLength(1);
    });
    expect(sentPayloads[0]?.context.mentions).toEqual([]);
    expect(sentPayloads[0]?.attachments).toEqual([
      {
        path: "/workspace/attachments/plot.png",
        name: "plot.png",
        mime_type: "image/png",
        size: 9,
        kind: "image",
      },
      {
        path: "/workspace/attachments/data-1.csv",
        name: "data-1.csv",
        mime_type: "text/csv",
        size: 9,
        kind: "file",
      },
    ]);
  });

  it("renders user bubble attachments as thumbnail + styled file card and opens them in PreviewPane", async () => {
    const opened: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/raw-url")) {
        return new Response(
          JSON.stringify({ url: "/api/filesystem/raw?token=t1", expires_at: 9999999999 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as typeof fetch;

    const messages: DisplayMessage[] = [
      {
        id: "u1",
        session_id: "sess_1",
        message_type: "user_input",
        display_content: "帮我看看这两个文件",
        data: {
          attachments: [
            {
              path: "/workspace/uploads/plot.png",
              name: "plot.png",
              mime_type: "image/png",
              size: 2048,
              kind: "image",
            },
            {
              path: "/workspace/uploads/data.csv",
              name: "data.csv",
              mime_type: "text/csv",
              size: 4096,
              kind: "file",
            },
          ],
        },
      } as DisplayMessage,
    ];

    const pinia = createPinia();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          readonly: true,
          hideHead: true,
          modelValue: "",
          messages,
          sessionId: "sess_1",
          pendingPermission: null,
          onOpenFile: (path: string) => opened.push(path),
        }),
    });
    app.use(pinia);
    useAuthStore(pinia).setSession("auth_tok", "alice");
    app.mount(root);
    await flush();

    const tile = root.querySelector<HTMLButtonElement>(".attachment-tile");
    const card = root.querySelector<HTMLButtonElement>(".attachment-card");
    expect(tile).not.toBeNull();
    expect(card).not.toBeNull();
    expect(card?.textContent).toContain("data.csv");

    tile?.click();
    card?.click();
    expect(opened).toEqual(["/workspace/uploads/plot.png", "/workspace/uploads/data.csv"]);
  });

  it("shows modified placeholder instead of replaced image when raw-url returns 409 file_modified", async () => {
    const opened: string[] = [];
    const seenUrls: string[] = [];
    const sha = "b".repeat(64);
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      seenUrls.push(url);
      if (url.startsWith("/api/filesystem/raw-url")) {
        return new Response(
          JSON.stringify({
            detail: { code: "file_modified", message: "file content has changed" },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as typeof fetch;

    const messages: DisplayMessage[] = [
      {
        id: "u_mod",
        session_id: "sess_1",
        message_type: "user_input",
        display_content: "这是什么",
        data: {
          attachments: [
            {
              path: "/workspace/uploads/shot.png",
              name: "shot.png",
              mime_type: "image/png",
              size: 1024,
              kind: "image",
              sha256: sha,
            },
          ],
        },
      } as DisplayMessage,
    ];

    const pinia = createPinia();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          readonly: true,
          hideHead: true,
          modelValue: "",
          messages,
          sessionId: "sess_1",
          pendingPermission: null,
          onOpenFile: (path: string) => opened.push(path),
        }),
    });
    app.use(pinia);
    useAuthStore(pinia).setSession("auth_tok", "alice");
    app.mount(root);
    await flush();

    expect(seenUrls.some((url) => url.includes(`expected_sha256=${sha}`))).toBe(true);
    const tile = root.querySelector<HTMLButtonElement>(".attachment-tile--modified");
    expect(tile).not.toBeNull();
    expect(root.querySelector(".attachment-img")).toBeNull();
    expect(tile?.textContent).toContain("原图已变更");

    tile?.click();
    expect(opened).toEqual(["/workspace/uploads/shot.png"]);
  });

  it("renders sent workspace_path mentions as clickable file reference chips in the user bubble", async () => {
    const opened: string[] = [];
    const messages: DisplayMessage[] = [
      {
        id: "u1",
        session_id: "sess_1",
        message_type: "user_input",
        display_content: "帮我分析一下",
        data: {
          composer_mentions: [
            { kind: "workspace_path", id: "/workspace/data-1.csv", label: "data-1.csv" },
          ],
        },
      } as DisplayMessage,
    ];

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          readonly: true,
          hideHead: true,
          modelValue: "",
          messages,
          pendingPermission: null,
          onOpenFile: (path: string) => opened.push(path),
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const chip = root.querySelector<HTMLButtonElement>(".ububble .inline-ref-chip");
    expect(chip).not.toBeNull();
    expect(chip?.textContent).toContain("@data-1.csv");
    expect(root.querySelector(".ububble")?.textContent).toContain("帮我分析一下");

    chip?.click();
    expect(opened).toEqual(["/workspace/data-1.csv"]);
  });

  it("renders attachment-only user message without an extra text bubble", async () => {
    const messages: DisplayMessage[] = [
      {
        id: "u_attach_only",
        session_id: "sess_1",
        message_type: "user_input",
        display_content: "",
        data: {
          attachments: [
            {
              path: "/workspace/uploads/report.docx",
              name: "report.docx",
              mime_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              size: 4096,
              kind: "file",
            },
          ],
        },
      } as DisplayMessage,
    ];

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          readonly: true,
          hideHead: true,
          modelValue: "",
          messages,
          sessionId: "sess_1",
          pendingPermission: null,
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    expect(root.querySelector(".attachment-card")).not.toBeNull();
    expect(root.querySelector(".ububble")).toBeNull();
  });

  it("dismisses a pending feedback.form card when the user sends an attachment-only message", async () => {
    const messages: DisplayMessage[] = [
      {
        id: "a_form",
        session_id: "sess_1",
        message_type: "tool_result",
        display_content: "",
        data: {
          ui: {
            kind: "feedback.form",
            payload: {
              prompt: "请确认接下来做哪件事。",
              questions: [
                {
                  id: "q1",
                  label: "接下来要继续的主线",
                  kind: "single_select",
                  required: true,
                  options: ["继续分析", "重新上传"],
                },
              ],
            },
          },
        },
      } as DisplayMessage,
      {
        id: "u_attach_only",
        session_id: "sess_1",
        message_type: "user_input",
        display_content: "",
        data: {
          input_origin: "composer",
          attachments: [
            {
              path: "/workspace/attachments/report.pdf",
              name: "report.pdf",
              mime_type: "application/pdf",
              size: 1024,
              kind: "file",
            },
          ],
        },
      } as DisplayMessage,
    ];

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          readonly: false,
          hideHead: true,
          modelValue: "",
          messages,
          sessionId: "sess_1",
          pendingPermission: null,
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    expect(root.querySelector(".feedback.form")).toBeNull();
    expect(root.querySelector('[data-testid="feedback-skipped-notice"]')?.textContent?.trim()).toBe(
      "已跳过表单填写",
    );
    expect(root.querySelector(".attachment-card")).not.toBeNull();
    expect(root.querySelector(".ububble")).toBeNull();
  });

  it("pastes PPT text+preview clipboard as plain text instead of uploading an image", async () => {
    const fsUrls: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/")) fsUrls.push(url);
      return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
    }) as typeof fetch;

    let currentText = "";
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: currentText,
          "onUpdate:modelValue": (value: string) => {
            currentText = value;
          },
          messages: [],
          pendingPermission: null,
          sessionId: "sess_1",
          projectId: null,
          composerEnabled: true,
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const editor = root.querySelector<HTMLElement>(".composer-textarea");
    expect(editor).not.toBeNull();

    const previewImg = new File([new Uint8Array([137, 80, 78, 71])], "image.png", {
      type: "image/png",
    });
    const pasteEvent = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(pasteEvent, "clipboardData", {
      value: {
        files: [previewImg],
        items: [],
        getData: (type: string) =>
          type === "text/plain"
            ? "复合"
            : type === "text/html"
              ? "<html><body><span>复合</span></body></html>"
              : "",
      },
    });
    editor!.dispatchEvent(pasteEvent);
    await flush();

    expect(pasteEvent.defaultPrevented).toBe(true);
    expect(currentText).toBe("复合");
    expect(editor!.textContent).toBe("复合");
    expect(root.querySelector(".attachment-chip")).toBeNull();
    expect(fsUrls).toEqual([]);
  });

  it("uploads pure clipboard screenshots, blocks raw HTML-only img paste, and honors composerAttachments=false", async () => {
    const uploaded: string[] = [];
    const fsUrls: string[] = [];
    const uploadNames = new Map<string, string>();
    let seq = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/")) fsUrls.push(url);
      if (url.startsWith("/api/filesystem/list")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/init") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        const id = `up_paste_${++seq}`;
        uploadNames.set(id, String(body.filename || "image.png"));
        return new Response(JSON.stringify({ upload_id: id }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/chunk") {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/complete") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        const name = uploadNames.get(String(body.upload_id)) || "image.png";
        return new Response(
          JSON.stringify({ path: `/workspace/attachments/${name}`, size: 4, ok: true }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
    }) as typeof fetch;

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_1",
          projectId: null,
          composerEnabled: true,
          onWorkspaceFileUploaded: (path: string) => uploaded.push(path),
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const editor = root.querySelector<HTMLElement>(".composer-textarea")!;

    // 1. HTML-only <img> without files or text/plain must be prevented so raw <img> is never injected.
    const htmlOnlyPaste = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(htmlOnlyPaste, "clipboardData", {
      value: {
        files: [],
        items: [],
        getData: (type: string) =>
          type === "text/html" ? '<img src="https://example.com/x.png">' : "",
      },
    });
    editor.dispatchEvent(htmlOnlyPaste);
    await flush();
    expect(htmlOnlyPaste.defaultPrevented).toBe(true);
    expect(uploaded).toEqual([]);
    expect(fsUrls).toEqual([]);

    // 2. Pure screenshot uploads as attachment.
    const shot = new File([new Uint8Array([1, 2, 3, 4])], "image.png", { type: "image/png" });
    const shotPaste = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(shotPaste, "clipboardData", {
      value: {
        files: [shot],
        items: [],
        getData: () => "",
      },
    });
    editor.dispatchEvent(shotPaste);
    await vi.waitFor(() => {
      expect(uploaded).toEqual(["/workspace/attachments/image.png"]);
    });
    await flush();
    expect(root.querySelectorAll(".attachment-chip")).toHaveLength(1);

    // 3. When composerAttachments=false, pasting a screenshot must NOT trigger uploads.
    app.unmount();
    root.remove();
    fsUrls.length = 0;
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_1",
          projectId: null,
          composerEnabled: true,
          composerAttachments: false,
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const disabledEditor = root.querySelector<HTMLElement>(".composer-textarea")!;
    const blockedPaste = new Event("paste", { bubbles: true, cancelable: true });
    Object.defineProperty(blockedPaste, "clipboardData", {
      value: {
        files: [shot],
        items: [],
        getData: () => "",
      },
    });
    disabledEditor.dispatchEvent(blockedPaste);
    await flush();
    expect(blockedPaste.defaultPrevented).toBe(true);
    expect(fsUrls).toEqual([]);
  });

  it("renders attached 2D chemical structure thumbnail cards above the input divider, keeps text clean, and sends as workspace_path mention", async () => {
    const sentPayloads: Array<{
      context: ComposerContext;
      attachments: WorkspaceAttachmentRef[];
      text?: string;
    }> = [];
    const openedChemPaths: string[] = [];

    globalThis.fetch = vi.fn(
      async () =>
        new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    ) as typeof fetch;

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_1",
          projectId: null,
          composerEnabled: true,
          onSend: (
            context: ComposerContext,
            attachments: WorkspaceAttachmentRef[],
            text?: string,
          ) => {
            sentPayloads.push({ context, attachments, text });
          },
          onOpenChemFile: (path: string) => {
            openedChemPaths.push(path);
          },
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    // Attach benzene structure card.
    const status1 = attachChemStructureToComposer({
      path: "/workspace/structures/benzene.mol",
      label: "benzene.mol",
      previewDataUrl: "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
      summary: "SMILES: c1ccccc1",
      kind: "molecule",
    });
    expect(status1).toBe("inserted");
    await flush();

    const strip = root.querySelector(".attachment-strip");
    expect(strip?.classList.contains("attachment-strip--divided")).toBe(true);
    const cards = root.querySelectorAll('[data-testid="composer-chem-card"]');
    expect(cards).toHaveLength(1);
    const img = cards[0]!.querySelector<HTMLImageElement>("img.attachment-chem-img");
    expect(img?.getAttribute("src")).toBe("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=");
    // Input box remains clean (no @file or SMILES text dumped into the editor).
    const editor = root.querySelector<HTMLElement>(".composer-textarea")!;
    expect(editor.textContent?.trim()).toBe("");
    expect(editor.classList.contains("is-empty")).toBe(true);

    // Updating the same path refreshes preview in-place without duplicating the card.
    const status2 = attachChemStructureToComposer({
      path: "/workspace/structures/benzene.mol",
      label: "benzene.mol",
      previewDataUrl: "data:image/svg+xml;base64,PHN2ZyB2PSIyIi8+",
      summary: "SMILES: Cc1ccccc1",
      kind: "molecule",
    });
    expect(status2).toBe("updated");
    await flush();
    expect(root.querySelectorAll('[data-testid="composer-chem-card"]')).toHaveLength(1);
    expect(
      root.querySelector<HTMLImageElement>("img.attachment-chem-img")?.getAttribute("src"),
    ).toBe("data:image/svg+xml;base64,PHN2ZyB2PSIyIi8+");

    // Clicking the card reopens the structure in Ketcher.
    root.querySelector<HTMLButtonElement>(".attachment-chem-main")!.click();
    expect(openedChemPaths).toEqual(["/workspace/structures/benzene.mol"]);

    // Send button is enabled even with empty draft text, and emits workspace_path mention.
    const sendBtn = root.querySelector<HTMLButtonElement>("button.action-btn:not(.action-btn--ghost)")!;
    expect(sendBtn.disabled).toBe(false);
    sendBtn.click();
    await flush();

    expect(sentPayloads).toHaveLength(1);
    expect(sentPayloads[0]!.context.mentions).toEqual([
      {
        kind: "workspace_path",
        id: "/workspace/structures/benzene.mol",
        label: "benzene.mol",
      },
    ]);
    // Card clears after send.
    expect(root.querySelectorAll('[data-testid="composer-chem-card"]')).toHaveLength(0);
  });

  it("preserves inline @mention wire token and range metadata on send", async () => {
    const sentPayloads: Array<{
      context: ComposerContext;
      attachments: WorkspaceAttachmentRef[];
      text?: string;
    }> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/composer/mentions/suggest")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                kind: "workspace_path",
                id: "/workspace/report.md",
                label: "report.md",
                subtitle: "/workspace/report.md",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200 });
    }) as typeof fetch;

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_mention",
          projectId: null,
          composerEnabled: true,
          onSend: (
            context: ComposerContext,
            attachments: WorkspaceAttachmentRef[],
            text?: string,
          ) => {
            sentPayloads.push({ context, attachments, text });
          },
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const editor = root.querySelector<HTMLElement>(".composer-textarea")!;
    editor.focus();
    editor.textContent = "check @rep";
    const range = document.createRange();
    range.setStart(editor.firstChild!, editor.textContent.length);
    range.collapse(true);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(range);
    editor.dispatchEvent(new Event("input", { bubbles: true }));

    await vi.waitFor(() => {
      expect(document.body.querySelector(".mention-picker .picker-item")).not.toBeNull();
    });
    const option = document.body.querySelector<HTMLButtonElement>(".mention-picker .picker-item")!;
    option.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
    await flush();

    const sendBtn = root.querySelector<HTMLButtonElement>(
      "button.action-btn:not(.action-btn--ghost)",
    )!;
    expect(sendBtn.disabled).toBe(false);
    sendBtn.click();
    await vi.waitFor(() => {
      expect(sentPayloads).toHaveLength(1);
    });

    expect(sentPayloads[0]!.text).toContain("@report.md");
    expect(sentPayloads[0]!.context.mentions).toHaveLength(1);
    const mention = sentPayloads[0]!.context.mentions[0]!;
    expect(mention.id).toBe("/workspace/report.md");
    expect(mention.range).toBeDefined();
    expect(
      sentPayloads[0]!.text!.slice(mention.range!.start, mention.range!.end),
    ).toBe("@report.md");
  });

  it("blocks sending when a workspace file upload has failed even if draft text is present", async () => {
    const sentPayloads: Array<{
      context: ComposerContext;
      attachments: WorkspaceAttachmentRef[];
      text?: string;
    }> = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/filesystem/list")) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url === "/api/filesystem/uploads/init") {
        return new Response(JSON.stringify({ detail: "Storage quota reached" }), {
          status: 500,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 200 });
    }) as typeof fetch;

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ChatPanel, {
          modelValue: "please analyze this file",
          messages: [],
          pendingPermission: null,
          sessionId: "sess_fail_upload",
          projectId: null,
          composerEnabled: true,
          onSend: (
            context: ComposerContext,
            attachments: WorkspaceAttachmentRef[],
            text?: string,
          ) => {
            sentPayloads.push({ context, attachments, text });
          },
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await flush();

    const fileInput = root.querySelector<HTMLInputElement>("input.attachment-input")!;
    const badFile = new File(["broken"], "broken.csv", { type: "text/csv" });
    Object.defineProperty(fileInput, "files", {
      value: [badFile],
      configurable: true,
    });
    fileInput.dispatchEvent(new Event("change"));
    await vi.waitFor(() => {
      expect(root!.querySelector(".attachment-file--failed")).not.toBeNull();
    });
    await flush();

    const sendBtn = root.querySelector<HTMLButtonElement>(
      "button.action-btn:not(.action-btn--ghost)",
    )!;
    expect(sendBtn.disabled).toBe(false);
    sendBtn.click();
    await flush();

    expect(sentPayloads).toHaveLength(0);
    expect(root.querySelector(".composer-hint")).toBeNull();
    const toasts = toastItems();
    expect(toasts.some((item) => item.variant === "danger" && item.title.trim().length > 0)).toBe(
      true,
    );
  });
});
