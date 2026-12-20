import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createApp, defineComponent, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import KetcherEditor from "@/components/chem/KetcherEditor.vue";
import {
  bindChemEditor,
  chemEditor,
  openChemEditor,
  openChemEditorWithStructure,
} from "@/composables/useChemEditor";
import {
  registerComposerChemAttachment,
  registerComposerInsert,
  type ComposerChemAttachment,
} from "@/composables/useComposerInsert";
import { KETCHER_IFRAME_URL } from "@/lib/chemEditor";
import type { KetcherApi, KetcherWindow } from "@/lib/ketcherBridge";
import { useAuthStore } from "@/stores/auth";

function createFakeKetcher(overrides: Partial<KetcherApi> = {}): KetcherApi {
  return {
    getKet: vi.fn().mockResolvedValue(
      JSON.stringify({
        root: { nodes: [{ $ref: "mol0" }] },
        mol0: { type: "molecule" },
      }),
    ),
    getSmiles: vi.fn().mockResolvedValue("CCO"),
    getMolfile: vi.fn().mockResolvedValue("V3000 MOL DATA"),
    getRxn: vi.fn().mockResolvedValue("V3000 RXN DATA"),
    containsReaction: vi.fn().mockReturnValue(false),
    setMolecule: vi.fn().mockResolvedValue(undefined),
    structService: {
      convert: vi.fn().mockResolvedValue({ struct: "" }),
      generateImageAsBase64: vi.fn().mockResolvedValue("PHN2Zz48L3N2Zz4="),
    },
    ...overrides,
  };
}

async function flushAsync() {
  await Promise.resolve();
  await Promise.resolve();
  await nextTick();
  await new Promise((r) => setTimeout(r, 0));
  await nextTick();
}

describe("KetcherEditor.vue", () => {
  let receivedAttachments: ComposerChemAttachment[] = [];
  let app: ReturnType<typeof createApp> | null = null;
  let root: HTMLElement | null = null;
  let savedEvents: Array<{ path: string; overwritten: boolean }> = [];
  let sentEvents: Array<{ path: string }> = [];

  function mountEditor(
    props: {
      projectId?: string | null;
      sessionId?: string | null;
      toolbarTarget?: HTMLElement | null;
    } = {},
  ) {
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuthStore().authSessionId = "tok_test";

    root = document.createElement("div");
    document.body.appendChild(root);

    const Host = defineComponent({
      setup() {
        registerComposerInsert(() => {});
        registerComposerChemAttachment((payload) => {
          receivedAttachments.push(payload);
          return "inserted";
        });
        return () =>
          h(KetcherEditor, {
            ...props,
            onSaved: (payload: { path: string; overwritten: boolean }) => savedEvents.push(payload),
            "onSent-to-chat": (payload: { path: string }) => sentEvents.push(payload),
          });
      },
    });
    app = createApp(Host);
    app.use(pinia);
    app.mount(root);
    return root;
  }

  beforeEach(() => {
    receivedAttachments = [];
    savedEvents = [];
    sentEvents = [];
    bindChemEditor("sess-chem");
    openChemEditor();
    chemEditor.filename = "ethanol.mol";
  });

  afterEach(() => {
    app?.unmount();
    root?.remove();
    app = null;
    root = null;
    vi.restoreAllMocks();
    bindChemEditor("");
  });

  it("mounts same-origin iframe with single workspace Save button and attaches 2D preview card on send", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ path: "/workspace/structures/ethanol.mol", ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    chemEditor.sourcePath = "/workspace/structures/ethanol.mol";
    chemEditor.readOnlySource = false;

    const el = mountEditor({ projectId: "proj-1", sessionId: null });
    await nextTick();

    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    expect(iframe).not.toBeNull();
    expect(iframe.getAttribute("src")).toBe(KETCHER_IFRAME_URL);
    expect(KETCHER_IFRAME_URL).toContain("save");
    expect(iframe.getAttribute("allow")).toContain("clipboard-read");
    expect(iframe.getAttribute("allow")).toContain("clipboard-write");

    // Top bar has Copy + single Save + Send to chat (no duplicate Save As or permanent path bar).
    const actionButtons = Array.from(el.querySelectorAll(".chem-bar-actions button"));
    expect(actionButtons).toHaveLength(3);
    expect(el.querySelector(".chem-source")).toBeNull();

    const fakeWin = {
      ketcher: createFakeKetcher(),
      isPolymerEditorTurnedOn: false,
    } as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    // Send to chat saves silently without showing a path toast.
    const sendBtn = el.querySelector('[data-testid="chem-send-btn"]') as HTMLButtonElement;
    expect(sendBtn).not.toBeNull();
    expect(sendBtn.disabled).toBe(false);
    sendBtn.click();
    await flushAsync();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/filesystem/write",
      expect.objectContaining({ method: "POST" }),
    );
    expect(el.querySelector('[data-testid="chem-toast"]')).toBeNull();
    expect(receivedAttachments).toEqual([
      {
        path: "/workspace/structures/ethanol.mol",
        label: "ethanol.mol",
        previewDataUrl: "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        summary: "SMILES: CCO",
        kind: "molecule",
      },
    ]);
    expect(savedEvents).toEqual([{ path: "/workspace/structures/ethanol.mol", overwritten: true }]);
    expect(sentEvents).toEqual([{ path: "/workspace/structures/ethanol.mol" }]);
  });

  it("opens Save popover with target directory and saves with floating toast on confirm", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ path: "/workspace/structures/aspirin.mol", ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const externalBar = document.createElement("div");
    document.body.appendChild(externalBar);

    const el = mountEditor({ projectId: "proj-1", toolbarTarget: externalBar });
    await nextTick();

    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    const fakeWin = {
      ketcher: createFakeKetcher(),
      isPolymerEditorTurnedOn: false,
    } as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    // Actions teleport cleanly into parent tab strip target.
    const saveBtn = externalBar.querySelector('[data-testid="chem-save-btn"]') as HTMLButtonElement;
    expect(saveBtn).not.toBeNull();
    saveBtn.click();
    await flushAsync();

    const popover = externalBar.querySelector('[data-testid="chem-save-popover"]');
    expect(popover).not.toBeNull();
    expect(externalBar.querySelector('[data-testid="chem-save-dest"]')?.textContent).toContain(
      "structures/",
    );

    const input = externalBar.querySelector("#chem-save-filename") as HTMLInputElement;
    input.value = "aspirin.mol";
    input.dispatchEvent(new Event("input"));
    await nextTick();

    popover!.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushAsync();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/filesystem/write",
      expect.objectContaining({ method: "POST" }),
    );
    expect(externalBar.querySelector('[data-testid="chem-save-popover"]')).toBeNull();
    expect(el.querySelector(".chem-toast--ok")?.textContent).toContain("aspirin.mol");
    externalBar.remove();
  });

  it("blocks saving an empty canvas with an error notice", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    const el = mountEditor({ projectId: "proj-1" });
    await nextTick();

    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    const fakeWin = {
      ketcher: createFakeKetcher({
        getKet: vi.fn().mockResolvedValue(JSON.stringify({ root: { nodes: [] } })),
      }),
      isPolymerEditorTurnedOn: false,
    } as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    const sendBtn = el.querySelector('[data-testid="chem-send-btn"]') as HTMLButtonElement;
    sendBtn.click();
    await flushAsync();

    expect(fetchMock).not.toHaveBeenCalled();
    expect(receivedAttachments).toHaveLength(0);
    expect(el.querySelector(".chem-toast--err")).not.toBeNull();
  });

  it("aligns auto filename prefix to macromolecule_ and starts a new file after canvas clear", async () => {
    const writtenPaths: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      const body = JSON.parse(String(init?.body || "{}")) as { path: string };
      writtenPaths.push(body.path);
      return new Response(JSON.stringify({ path: body.path, ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    // Fresh unnamed editor canvas.
    chemEditor.filename = "";
    chemEditor.sourcePath = null;
    chemEditor.savedPath = null;

    const el = mountEditor({ projectId: "proj-1" });
    await nextTick();

    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    const changeListeners = new Set<() => void>();
    const macroKet = JSON.stringify({
      root: { nodes: [{ $ref: "monomer0" }] },
      monomer0: { type: "monomer", templateId: "A___Alanine" },
    });
    const molKet = JSON.stringify({
      root: { nodes: [{ $ref: "mol0" }] },
      mol0: { type: "molecule" },
    });
    let currentKet = macroKet;
    const fakeWin = {
      ketcher: createFakeKetcher({
        getKet: vi.fn(async () => currentKet),
        structService: {
          convert: vi.fn().mockResolvedValue({ struct: "PEPTIDE1{A}$$$$V2.0" }),
          generateImageAsBase64: vi.fn().mockResolvedValue("PHN2Zz48L3N2Zz4="),
        },
        changeEvent: {
          add: (fn: () => void) => changeListeners.add(fn),
          remove: (fn: () => void) => changeListeners.delete(fn),
        },
      }),
      isPolymerEditorTurnedOn: true,
    } as unknown as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    // First send in macro mode generates macromolecule_<stamp>.ket (not molecule_...).
    const sendBtn = el.querySelector('[data-testid="chem-send-btn"]') as HTMLButtonElement;
    sendBtn.click();
    await flushAsync();
    expect(writtenPaths).toHaveLength(1);
    expect(writtenPaths[0]).toMatch(/^\/workspace\/structures\/macromolecule_\d{8}_\d{6}\.ket$/);

    // User clears canvas, switches back to micro mode, draws a new molecule, and sends again.
    currentKet = JSON.stringify({ root: { nodes: [] } });
    for (const fn of changeListeners) fn();
    await new Promise((r) => setTimeout(r, 110));
    await flushAsync();

    fakeWin.isPolymerEditorTurnedOn = false;
    currentKet = molKet;
    sendBtn.click();
    await flushAsync();

    expect(writtenPaths).toHaveLength(2);
    expect(writtenPaths[1]).toMatch(
      /^\/workspace\/structures\/molecule_\d{8}_\d{6}(?:_\d+)?\.mol$/,
    );
    expect(writtenPaths[1]).not.toBe(writtenPaths[0]);
    expect(receivedAttachments).toHaveLength(2);
  });

  it("loads untitled workspace .mol file intact and centers the viewport after init", async () => {
    const untitledMol = [
      "",
      "  -INDIGO-12012600072D",
      "",
      "  0  0  0  0  0  0  0  0  0  0  0 V3000",
      "M  V30 BEGIN CTAB",
      "M  V30 COUNTS 1 0 0 0 0",
      "M  V30 BEGIN ATOM",
      "M  V30 1 C 0.0 0.0 0.0 0",
      "M  V30 END ATOM",
      "M  V30 END CTAB",
      "M  END",
    ].join("\n");

    openChemEditorWithStructure({
      path: "/workspace/structures/molecule_20261201_000748.mol",
      content: untitledMol,
    });

    const el = mountEditor({ projectId: "proj-1" });
    await nextTick();

    const setMolecule = vi.fn().mockResolvedValue(undefined);
    const resizeViewBox = vi.fn();
    const centerViewportAccordingToStruct = vi.fn();
    const fakeStruct = { isBlank: () => false };
    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    const fakeWin = {
      ketcher: createFakeKetcher({
        setMolecule,
        editor: {
          struct: () => fakeStruct,
          zoom: vi.fn().mockReturnValue(1),
          centerViewportAccordingToStruct,
          render: {
            clientArea: { clientWidth: 420, clientHeight: 500 } as HTMLElement,
            resizeViewBox,
          },
        },
      }),
      isPolymerEditorTurnedOn: false,
    } as unknown as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    expect(setMolecule).toHaveBeenCalledTimes(1);
    expect(setMolecule.mock.calls[0]?.[0]).toBe(untitledMol);
    expect(resizeViewBox).toHaveBeenCalled();
    expect(centerViewportAccordingToStruct).toHaveBeenCalledWith(fakeStruct);
  });

  it("blocks overwriting a protected 3D source in /workspace/structures and transitions to writable 2D copy after saving", async () => {
    const mol3d = [
      "Pose1",
      "  RDKit          3D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "    1.0000    2.0000    3.5000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "    2.2000    2.0000    3.5000 O   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");

    const writtenPaths: string[] = [];
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      const body = JSON.parse(String(init?.body || "{}")) as { path: string };
      writtenPaths.push(body.path);
      return new Response(JSON.stringify({ path: body.path, ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    openChemEditorWithStructure({
      path: "/workspace/structures/pose1.mol",
      content: mol3d,
    });
    expect(chemEditor.sourceIs3d).toBe(true);
    expect(chemEditor.readOnlySource).toBe(true);
    expect(chemEditor.filename).toBe("pose1_2d.mol");

    let resolveLayout: ((v: { struct: string }) => void) | null = null;
    const layoutPromise = new Promise<{ struct: string }>((r) => {
      resolveLayout = r;
    });

    const el = mountEditor({ projectId: "proj-1" });
    await nextTick();

    const iframe = el.querySelector("iframe") as HTMLIFrameElement;
    const fakeWin = {
      ketcher: createFakeKetcher({
        structService: {
          convert: vi.fn().mockResolvedValue({ struct: "" }),
          generateImageAsBase64: vi.fn().mockResolvedValue("PHN2Zz48L3N2Zz4="),
          layout: vi.fn().mockReturnValue(layoutPromise),
        },
      }),
      isPolymerEditorTurnedOn: false,
    } as unknown as KetcherWindow;
    Object.defineProperty(iframe, "contentWindow", {
      value: fakeWin,
      configurable: true,
    });
    window.dispatchEvent(
      new MessageEvent("message", { source: fakeWin, data: { eventType: "init" } }),
    );
    await flushAsync();

    // While 3D -> 2D layout is still running, loading overlay stays up and buttons stay disabled.
    expect(el.querySelector(".chem-loading")).not.toBeNull();
    expect((el.querySelector('[data-testid="chem-save-btn"]') as HTMLButtonElement).disabled).toBe(
      true,
    );

    resolveLayout!({
      struct: JSON.stringify({ root: { nodes: [{ $ref: "mol0" }] }, mol0: { type: "molecule" } }),
    });
    await flushAsync();
    expect(el.querySelector(".chem-loading")).toBeNull();

    // User opens Save popover and attempts to overwrite the original 3D filename `pose1.mol`.
    const saveBtn = el.querySelector('[data-testid="chem-save-btn"]') as HTMLButtonElement;
    saveBtn.click();
    await flushAsync();

    const input = el.querySelector("#chem-save-filename") as HTMLInputElement;
    input.value = "pose1.mol";
    input.dispatchEvent(new Event("input"));
    await nextTick();

    const popover = el.querySelector('[data-testid="chem-save-popover"]')!;
    popover.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushAsync();

    // Overwrite of the 3D source must be rejected without writing.
    expect(fetchMock).not.toHaveBeenCalled();
    expect(el.querySelector(".chem-save-err")?.textContent).toBeTruthy();

    // Saving under the non-colliding 2D copy name succeeds and transitions document state to writable 2D.
    input.value = "pose1_2d.mol";
    input.dispatchEvent(new Event("input"));
    await nextTick();
    popover.dispatchEvent(new Event("submit", { cancelable: true }));
    await flushAsync();

    expect(writtenPaths).toEqual(["/workspace/structures/pose1_2d.mol"]);
    expect(chemEditor.sourcePath).toBe("/workspace/structures/pose1_2d.mol");
    expect(chemEditor.sourceIs3d).toBe(false);
    expect(chemEditor.readOnlySource).toBe(false);
  });
});
