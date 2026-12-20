import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  bindChemEditor,
  chemEditor,
  closeChemEditorTab,
  openChemEditor,
} from "@/composables/useChemEditor";
import { registerAllExtensions } from "@/extensions/bootstrap";
import { registerCoreExtensions } from "@/extensions/core";
import { registerPharmaExtension } from "@/extensions/pharma";
import { openChemWorkspaceFile } from "@/extensions/pharma/actions";
import {
  getChatUiBlockContribution,
  getComposerToolbarItems,
  getMatchingPreviewBanners,
  getPreviewTools,
  getWorkbenchTabs,
  resetExtensionRegistry,
} from "@/extensions/registry";
import {
  emitWorkspaceFileMoved,
  emitWorkspaceSessionChanged,
  resetWorkspaceBus,
} from "@/extensions/workspaceBus";
import { fileTypeIcon } from "@/lib/fileTypeIcon";
import {
  previewKindFromPath,
  previewKindLabel,
  usesDirectRawUrl,
  usesHeadTextPreview,
  usesTextPreview,
} from "@/lib/previewKind";

describe("extension registry core/domain isolation", () => {
  beforeEach(() => {
    resetExtensionRegistry();
    resetWorkspaceBus();
  });

  afterEach(() => {
    // Restore default full extension registrations for subsequent test files in the worker.
    closeChemEditorTab();
    bindChemEditor("");
    resetExtensionRegistry();
    resetWorkspaceBus();
    registerAllExtensions();
  });

  it("operates cleanly in domain-neutral core-only mode without pharma registered", () => {
    registerCoreExtensions();

    expect(previewKindFromPath("/workspace/report.md")).toBe("markdown");
    expect(previewKindFromPath("/workspace/plot.png")).toBe("image");
    expect(previewKindFromPath("/workspace/table.csv")).toBe("csv");

    // Domain formats gracefully degrade to binary/default icon when pharma is absent.
    expect(previewKindFromPath("/workspace/1abc.pdb")).toBe("binary");
    expect(previewKindFromPath("/workspace/seq.fasta")).toBe("binary");
    expect(previewKindFromPath("/workspace/mol.ket")).toBe("binary");
    expect(fileTypeIcon("1abc.pdb").name).toBe("i-file");

    expect(getChatUiBlockContribution("molecule")).toBeNull();
    expect(getChatUiBlockContribution("sar_matrix")).toBeNull();
    expect(getComposerToolbarItems()).toHaveLength(0);
    expect(getWorkbenchTabs().map((t) => t.id)).toEqual(["image-canvas"]);
    expect(getPreviewTools().map((t) => t.id)).toEqual(["core.put-on-canvas"]);
  });

  it("mounts pharma vertical capabilities cleanly via declarative contributions", () => {
    registerCoreExtensions();
    registerPharmaExtension();

    expect(previewKindFromPath("/workspace/1abc.pdb")).toBe("protein");
    expect(previewKindLabel("protein")).toBe("Structure");
    expect(usesDirectRawUrl("protein")).toBe(true);

    expect(previewKindFromPath("/workspace/seq.fasta")).toBe("sequence");
    expect(previewKindLabel("sequence")).toBe("Sequence");
    expect(usesTextPreview("sequence")).toBe(true);
    expect(usesHeadTextPreview("sequence")).toBe(true);

    expect(previewKindFromPath("/workspace/ligand.smi")).toBe("text");
    expect(getMatchingPreviewBanners("/workspace/ligand.smi", "smi", true)).toHaveLength(1);
    expect(getMatchingPreviewBanners("/workspace/ligand.smi", "smi", false)).toHaveLength(0);
    expect(fileTypeIcon("1abc.pdb").tone).toBe("science");
    expect(fileTypeIcon("seq.fasta").name).toBe("i-flask");

    expect(getChatUiBlockContribution("molecule")?.hideTitle).toBe(true);
    expect(getChatUiBlockContribution("sar_matrix")).toBeNull();

    expect(getWorkbenchTabs().map((t) => t.id)).toEqual(["chem-editor", "image-canvas"]);
    // Composer toolbar shortcut for Ketcher is commented out by default; workbench tab remains available.
    expect(getComposerToolbarItems()).toHaveLength(0);

    // Workspace lifecycle bus propagates session changes and file moves into chemEditor.
    // Without an active workspace host (e.g. FilesView / SnapshotView), opening a chem file is a safe no-op.
    openChemWorkspaceFile("/workspace/isolated.mol");
    expect(chemEditor.tabOpen).toBe(false);

    emitWorkspaceSessionChanged("sess_ext_1");
    openChemEditor();
    chemEditor.sourcePath = "/workspace/a.mol";
    emitWorkspaceFileMoved("/workspace/a.mol", "/workspace/b.mol");
    expect(chemEditor.sourcePath).toBe("/workspace/b.mol");
  });
});
