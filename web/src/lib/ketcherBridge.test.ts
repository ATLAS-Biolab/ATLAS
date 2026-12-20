import { describe, expect, it, vi } from "vitest";
import {
  centerKetcherView,
  exportChemPreviewDataUrl,
  exportChemSnapshot,
  loadStructureIntoKetcher,
  normalizeStructurePayload,
  waitForKetcherReady,
  type KetcherApi,
  type KetcherWindow,
} from "@/lib/ketcherBridge";

function mockKetcher(overrides: Partial<KetcherApi> = {}): KetcherApi {
  return {
    getKet: vi.fn().mockResolvedValue(
      JSON.stringify({
        root: { nodes: [{ $ref: "mol0" }] },
        mol0: { type: "molecule" },
      }),
    ),
    getSmiles: vi.fn().mockResolvedValue("CCO"),
    getMolfile: vi.fn().mockResolvedValue("V3000 MOL"),
    getRxn: vi.fn().mockResolvedValue("V3000 RXN"),
    containsReaction: vi.fn().mockReturnValue(false),
    setMolecule: vi.fn().mockResolvedValue(undefined),
    setHelm: vi.fn().mockResolvedValue(undefined),
    switchToMacromoleculesMode: vi.fn(),
    switchToMoleculesMode: vi.fn(),
    ...overrides,
  };
}

describe("ketcherBridge", () => {
  it("resolves waitForKetcherReady on init postMessage", async () => {
    const fakeWin = {} as KetcherWindow;
    const iframe = document.createElement("iframe");
    Object.defineProperty(iframe, "contentWindow", { value: fakeWin, configurable: true });

    const promise = waitForKetcherReady(iframe, { timeoutMs: 2000 });
    fakeWin.ketcher = mockKetcher();
    window.dispatchEvent(
      new MessageEvent("message", {
        source: fakeWin,
        data: { eventType: "init" },
      }),
    );

    const resolved = await promise;
    expect(resolved).toBe(fakeWin);
  });

  it("exports small molecule as V2000 .mol with SMILES summary", async () => {
    const ketcher = mockKetcher();
    const snap = await exportChemSnapshot({ ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow);
    expect(snap.empty).toBe(false);
    expect(snap.kind).toBe("molecule");
    expect(snap.ext).toBe("mol");
    expect(snap.content).toBe("V3000 MOL");
    expect(snap.summaryLabel).toBe("SMILES");
    expect(snap.summaryValue).toBe("CCO");
    expect(ketcher.getMolfile).toHaveBeenCalledWith("v2000");
  });

  it("exports reactions as V3000 .rxn with Reaction SMILES", async () => {
    const ketcher = mockKetcher({
      containsReaction: vi.fn().mockReturnValue(true),
      getSmiles: vi.fn().mockResolvedValue("CC>>CCO"),
    });
    const snap = await exportChemSnapshot({ ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow);
    expect(snap.kind).toBe("reaction");
    expect(snap.ext).toBe("rxn");
    expect(snap.content).toBe("V3000 RXN");
    expect(snap.summaryLabel).toBe("Reaction SMILES");
    expect(snap.summaryValue).toBe("CC>>CCO");
  });

  it("exports macromolecules as .ket and extracts HELM via structService.convert", async () => {
    const macroKet = JSON.stringify({
      root: { nodes: [{ $ref: "monomer0" }] },
      monomer0: { type: "monomer", templateId: "A___Alanine" },
    });
    const convert = vi.fn().mockResolvedValue({ struct: "PEPTIDE1{A.G.K}$$$$V2.0" });
    const ketcher = mockKetcher({
      getKet: vi.fn().mockResolvedValue(macroKet),
      getSmiles: vi.fn().mockRejectedValue(new Error("SMILES format is not available in macro mode")),
      structService: { convert },
    });

    const snap = await exportChemSnapshot({ ketcher, isPolymerEditorTurnedOn: true } as KetcherWindow);
    expect(snap.kind).toBe("macromolecule");
    expect(snap.ext).toBe("ket");
    expect(snap.content).toBe(macroKet);
    expect(snap.summaryLabel).toBe("HELM");
    expect(snap.summaryValue).toBe("PEPTIDE1{A.G.K}$$$$V2.0");
    expect(convert).toHaveBeenCalledWith({
      struct: macroKet,
      output_format: "chemical/x-helm",
    });
    expect(ketcher.getSmiles).not.toHaveBeenCalled();
  });

  it("returns empty snapshot when KET root has no nodes", async () => {
    const ketcher = mockKetcher({
      getKet: vi.fn().mockResolvedValue(JSON.stringify({ root: { nodes: [] } })),
    });
    const snap = await exportChemSnapshot({ ketcher } as KetcherWindow);
    expect(snap.empty).toBe(true);
    expect(ketcher.getMolfile).not.toHaveBeenCalled();
  });

  it("switches to macro mode when loading a macromolecule structure", async () => {
    const ketcher = mockKetcher();
    const win = { ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow;
    await loadStructureIntoKetcher(win, '{"root":{"nodes":[]}}', { mode: "macro", ext: "ket" });
    expect(ketcher.switchToMacromoleculesMode).toHaveBeenCalled();
    expect(ketcher.setMolecule).toHaveBeenCalledWith('{"root":{"nodes":[]}}', { needZoom: true });
  });

  it("preserves leading blank title line and spaces when loading untitled V2000/V3000 Molfiles", async () => {
    const untitledV3000 = [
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
    ].join("\r\n");

    const ketcher = mockKetcher();
    const win = { ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow;
    await loadStructureIntoKetcher(win, `\uFEFF${untitledV3000}\r\n`, { mode: "micro", ext: "mol" });

    const passed = (ketcher.setMolecule as ReturnType<typeof vi.fn>).mock.calls[0]?.[0] as string;
    const lines = passed.split("\n");
    expect(lines[0]).toBe("");
    expect(lines[1]).toBe("  -INDIGO-12012600072D");
    expect(lines[2]).toBe("");
    expect(lines[3]).toContain("V3000");
    expect(lines[lines.length - 1]).toBe("M  END");

    // Single-line notations like SMILES and HELM still trim leading/trailing whitespace.
    expect(normalizeStructurePayload("  CCO \n", "smi")).toBe("CCO");
    expect(normalizeStructurePayload("  PEPTIDE1{A.G}$$$$V2.0 \n", "helm")).toBe(
      "PEPTIDE1{A.G}$$$$V2.0",
    );
  });

  it("re-centers micro canvas viewport after load and skips zero-size or blank canvases", () => {
    const resizeViewBox = vi.fn();
    const zoom = vi.fn().mockReturnValue(1);
    const centerViewportAccordingToStruct = vi.fn();
    const structObj = { isBlank: () => false };
    const ketcher = mockKetcher({
      editor: {
        struct: () => structObj,
        zoom,
        centerViewportAccordingToStruct,
        render: {
          clientArea: { clientWidth: 420, clientHeight: 500 } as HTMLElement,
          resizeViewBox,
        },
      },
    });

    centerKetcherView({ ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow, {
      resetZoom: true,
    });
    expect(zoom).toHaveBeenCalledWith(1);
    expect(resizeViewBox).toHaveBeenCalledTimes(1);
    expect(centerViewportAccordingToStruct).toHaveBeenCalledWith(structObj);

    // Zero-size hidden canvas should not trigger a bad resize/center.
    resizeViewBox.mockClear();
    centerViewportAccordingToStruct.mockClear();
    const hiddenKetcher = mockKetcher({
      editor: {
        struct: () => structObj,
        zoom,
        centerViewportAccordingToStruct,
        render: {
          clientArea: { clientWidth: 0, clientHeight: 0 } as HTMLElement,
          resizeViewBox,
        },
      },
    });
    centerKetcherView({ ketcher: hiddenKetcher, isPolymerEditorTurnedOn: false } as KetcherWindow);
    expect(resizeViewBox).not.toHaveBeenCalled();
    expect(centerViewportAccordingToStruct).not.toHaveBeenCalled();
  });

  it("renders 2D SVG preview data URL via Indigo structService when includePreview is enabled", async () => {
    const generateImageAsBase64 = vi.fn().mockResolvedValue("PHN2Zy8+");
    const ketcher = mockKetcher({
      structService: {
        convert: vi.fn().mockResolvedValue({ struct: "" }),
        generateImageAsBase64,
      },
    });
    const snap = await exportChemSnapshot(
      { ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow,
      { includePreview: true },
    );
    expect(snap.previewDataUrl).toBe("data:image/svg+xml;base64,PHN2Zy8+");
    expect(generateImageAsBase64).toHaveBeenCalledWith(snap.ket, {
      outputFormat: "svg",
      backgroundColor: "255, 255, 255",
    });
  });

  it("captures polymer SVG canvas for macromolecules preview when available", async () => {
    const doc = document.implementation.createHTMLDocument("ketcher");
    const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("id", "polymer-editor-canvas");
    const drawn = doc.createElementNS("http://www.w3.org/2000/svg", "g");
    drawn.setAttribute("class", "drawn-structures");
    drawn.innerHTML = '<circle cx="40" cy="40" r="12" />';
    svg.appendChild(drawn);
    doc.body.appendChild(svg);
    svg.getBoundingClientRect = () =>
      ({ x: 0, y: 0, width: 400, height: 300, top: 0, left: 0, right: 400, bottom: 300, toJSON: () => ({}) }) as DOMRect;
    drawn.getBoundingClientRect = () =>
      ({ x: 20, y: 20, width: 80, height: 40, top: 20, left: 20, right: 100, bottom: 60, toJSON: () => ({}) }) as DOMRect;

    const preview = await exportChemPreviewDataUrl(
      { ketcher: mockKetcher(), isPolymerEditorTurnedOn: true, document: doc } as unknown as KetcherWindow,
      { kind: "macromolecule", ket: "{}", content: "{}" },
    );
    expect(preview).toContain("data:image/svg+xml;charset=utf-8,");
    expect(decodeURIComponent(preview)).toContain('viewBox="8 8 104 64"');
  });

  it("falls back to capturing the live micro-mode SVG canvas when Indigo render fails", async () => {
    const doc = document.implementation.createHTMLDocument("ketcher");
    const host = doc.createElement("div");
    host.setAttribute("data-testid", "ketcher-canvas");
    const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    const path = doc.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M10,10 L60,10 L60,50 Z");
    path.setAttribute("stroke", "#000000");
    path.setAttribute("fill", "none");
    (path as unknown as SVGGraphicsElement).getBBox = () =>
      ({ x: 10, y: 10, width: 50, height: 40 }) as DOMRect;
    svg.appendChild(path);
    host.appendChild(svg);
    doc.body.appendChild(host);

    const ketcher = mockKetcher({
      structService: {
        convert: vi.fn().mockResolvedValue({ struct: "" }),
        generateImageAsBase64: vi.fn().mockRejectedValue(new Error("render error")),
      },
    });
    const preview = await exportChemPreviewDataUrl(
      { ketcher, isPolymerEditorTurnedOn: false, document: doc } as unknown as KetcherWindow,
      { kind: "molecule", ket: "{}", content: "MOL" },
    );
    expect(preview).toContain("data:image/svg+xml;charset=utf-8,");
    expect(decodeURIComponent(preview)).toContain('viewBox="-2 -2 74 64"');
  });

  it("returns empty preview gracefully if image export fails", async () => {
    const ketcher = mockKetcher({
      structService: {
        convert: vi.fn().mockResolvedValue({ struct: "" }),
        generateImageAsBase64: vi.fn().mockRejectedValue(new Error("render error")),
      },
    });
    const preview = await exportChemPreviewDataUrl(
      { ketcher, isPolymerEditorTurnedOn: false } as KetcherWindow,
      { kind: "molecule", ket: "{}", content: "MOL" },
    );
    expect(preview).toBe("");
  });

  it("auto-cleans 3D molfiles with explicit H via layout -> fold H -> layout and leaves 2D untouched", async () => {
    const mol2d = [
      "Flat",
      "  Ketcher 2D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "    1.4000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");
    const mol3dWithH = [
      "Docked",
      "  RDKit 3D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "    1.0000    2.0000    3.5000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "    1.8000    2.2000    4.1000 H   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");
    const mol3dNoH = [
      "DockedHeavy",
      "  RDKit 3D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "    1.0000    2.0000    3.5000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "    2.2000    2.0000    3.5000 O   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");

    // 1. Native 2D molfile bypasses Indigo cleaning completely.
    const layout2d = vi.fn();
    const fold2d = vi.fn();
    const k2d = mockKetcher({
      structService: { convert: vi.fn(), layout: layout2d, toggleExplicitHydrogens: fold2d },
    });
    const r2d = await loadStructureIntoKetcher(
      { ketcher: k2d, isPolymerEditorTurnedOn: false } as KetcherWindow,
      mol2d,
      { ext: "mol" },
    );
    expect(r2d.cleanedFrom3d).toBe(false);
    expect(layout2d).not.toHaveBeenCalled();
    expect(fold2d).not.toHaveBeenCalled();
    expect(k2d.setMolecule).toHaveBeenCalledWith(mol2d, { needZoom: true });

    // 2. 3D molfile with explicit H runs layout -> toggleExplicitHydrogens -> layout.
    const callOrder: string[] = [];
    const layout3d = vi.fn(async ({ struct }: { struct: string }) => {
      callOrder.push(`layout:${struct === mol3dWithH ? "raw3d" : "folded"}`);
      return { struct: struct === mol3dWithH ? "KET_LAID_OUT" : "KET_FINAL_2D" };
    });
    const fold3d = vi.fn(async ({ struct }: { struct: string }) => {
      callOrder.push(`fold:${struct}`);
      return { struct: "KET_FOLDED" };
    });
    const k3d = mockKetcher({
      structService: { convert: vi.fn(), layout: layout3d, toggleExplicitHydrogens: fold3d },
    });
    const r3d = await loadStructureIntoKetcher(
      { ketcher: k3d, isPolymerEditorTurnedOn: false } as KetcherWindow,
      mol3dWithH,
      { ext: "mol" },
    );
    expect(r3d.cleanedFrom3d).toBe(true);
    expect(callOrder).toEqual(["layout:raw3d", "fold:KET_LAID_OUT", "layout:folded"]);
    expect(k3d.setMolecule).toHaveBeenCalledWith("KET_FINAL_2D", { needZoom: true });

    // 3. 3D molfile WITHOUT explicit H runs layout once and does NOT call toggleExplicitHydrogens.
    const layoutHeavy = vi.fn().mockResolvedValue({ struct: "KET_HEAVY_2D" });
    const foldHeavy = vi.fn();
    const kHeavy = mockKetcher({
      structService: { convert: vi.fn(), layout: layoutHeavy, toggleExplicitHydrogens: foldHeavy },
    });
    const rHeavy = await loadStructureIntoKetcher(
      { ketcher: kHeavy, isPolymerEditorTurnedOn: false } as KetcherWindow,
      mol3dNoH,
      { ext: "mol" },
    );
    expect(rHeavy.cleanedFrom3d).toBe(true);
    expect(layoutHeavy).toHaveBeenCalledTimes(1);
    expect(foldHeavy).not.toHaveBeenCalled();
    expect(kHeavy.setMolecule).toHaveBeenCalledWith("KET_HEAVY_2D", { needZoom: true });

    // 4. Fail-safe fallback when Indigo layout fails: loads original molfile without throwing.
    const kFail = mockKetcher({
      structService: {
        convert: vi.fn(),
        layout: vi.fn().mockRejectedValue(new Error("indigo wasm error")),
        toggleExplicitHydrogens: vi.fn(),
      },
    });
    const rFail = await loadStructureIntoKetcher(
      { ketcher: kFail, isPolymerEditorTurnedOn: false } as KetcherWindow,
      mol3dWithH,
      { ext: "mol" },
    );
    expect(rFail.cleanedFrom3d).toBe(false);
    expect(kFail.setMolecule).toHaveBeenCalledWith(mol3dWithH, { needZoom: true });
  });
});
