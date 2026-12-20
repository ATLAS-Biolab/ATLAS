import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  bindChemEditor,
  chemEditor,
  closeChemEditorTab,
  detachChemScratchDocument,
  markChemPathsCommitted,
  nextAutoChemFilename,
  openChemEditor,
  openChemEditorWithStructure,
  recordChemSavedFilename,
  relocateChemEditorPath,
  selectChemSdfRecord,
  writeWorkspaceStructureFile,
} from "@/composables/useChemEditor";
import { useAuthStore } from "@/stores/auth";

describe("useChemEditor", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    const auth = useAuthStore();
    auth.authSessionId = "tok_test";
    bindChemEditor("sess-a");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    bindChemEditor("");
  });

  it("isolates state across session switches and leaves fresh filename deferred", () => {
    openChemEditor();
    expect(chemEditor.tabOpen).toBe(true);
    expect(chemEditor.active).toBe(true);
    expect(chemEditor.filename).toBe("");

    bindChemEditor("sess-b");
    expect(chemEditor.tabOpen).toBe(false);
    expect(chemEditor.active).toBe(false);
    expect(chemEditor.filename).toBe("");
    expect(chemEditor.sourcePath).toBeNull();
  });

  it("detaches auto-named scratch files on canvas clear / chat commit without touching user-named files", () => {
    openChemEditor();
    const fixedTime = new Date(2026, 10, 30, 23, 35, 0);
    const first = nextAutoChemFilename("molecule", fixedTime);
    expect(first).toBe("molecule_20261130_233500.mol");

    chemEditor.filename = first;
    chemEditor.sourcePath = `/workspace/structures/${first}`;
    chemEditor.savedPath = `/workspace/structures/${first}`;
    recordChemSavedFilename(first);

    // Committing the sent chat message detaches the auto-named scratch file.
    markChemPathsCommitted([`/workspace/structures/${first}`]);
    expect(chemEditor.sourcePath).toBeNull();
    expect(chemEditor.savedPath).toBeNull();
    expect(chemEditor.filename).toBe("");

    // Even within the exact same second, the next auto filename gets a unique suffix.
    expect(nextAutoChemFilename("molecule", fixedTime)).toBe("molecule_20261130_233500_2.mol");

    // Explicitly user-named workspace files stay attached across clear/commit.
    chemEditor.filename = "aspirin.mol";
    chemEditor.sourcePath = "/workspace/structures/aspirin.mol";
    chemEditor.savedPath = "/workspace/structures/aspirin.mol";
    expect(detachChemScratchDocument()).toBe(false);
    markChemPathsCommitted(["/workspace/structures/aspirin.mol"]);
    expect(chemEditor.sourcePath).toBe("/workspace/structures/aspirin.mol");
  });

  it("splits multi-molecule SDF and protects the library from in-place overwrite", () => {
    const sdf = [
      "Hit_A\n  RDKit\n\n  1  0  0\nM  END\n$$$$",
      "Hit_B\n  RDKit\n\n  1  0  0\nM  END\n$$$$",
    ].join("\n");

    openChemEditorWithStructure({ path: "/workspace/screen.sdf", content: sdf });
    expect(chemEditor.sdfTotal).toBe(2);
    expect(chemEditor.sdfRecords).toHaveLength(2);
    expect(chemEditor.sourcePath).toBeNull();
    expect(chemEditor.readOnlySource).toBe(true);
    expect(chemEditor.filename).toBe("screen_1.mol");
    expect(chemEditor.pendingLoad?.content).toContain("Hit_A");

    selectChemSdfRecord(1);
    expect(chemEditor.sdfIndex).toBe(1);
    expect(chemEditor.filename).toBe("screen_2.mol");
    expect(chemEditor.pendingLoad?.content).toContain("Hit_B");
  });

  it("marks /shared and /public files as read-only sources", () => {
    openChemEditorWithStructure({
      path: "/shared/lead.mol",
      content: "Mol\n  RDKit\n\n  1  0  0\nM  END\n",
    });
    expect(chemEditor.sourcePath).toBe("/shared/lead.mol");
    expect(chemEditor.readOnlySource).toBe(true);

    closeChemEditorTab();
    expect(chemEditor.tabOpen).toBe(false);
    expect(chemEditor.active).toBe(false);
    // Closing the tab resets document state so reopening starts a clean blank canvas.
    expect(chemEditor.sourcePath).toBeNull();
    expect(chemEditor.filename).toBe("");
    expect(chemEditor.pendingLoad).toBeNull();
  });

  it("relocates open editor paths when files or folders move in workspace", () => {
    openChemEditorWithStructure({
      path: "/workspace/structures/hit1.mol",
      content: "Mol\n  RDKit\n\n  1  0  0\nM  END\n",
    });
    chemEditor.savedPath = "/workspace/structures/hit1.mol";

    relocateChemEditorPath("/workspace/structures", "/workspace/archive");
    expect(chemEditor.sourcePath).toBe("/workspace/archive/hit1.mol");
    expect(chemEditor.savedPath).toBe("/workspace/archive/hit1.mol");
    expect(chemEditor.filename).toBe("hit1.mol");

    relocateChemEditorPath("/workspace/archive/hit1.mol", "/workspace/archive/lead_v2.mol");
    expect(chemEditor.sourcePath).toBe("/workspace/archive/lead_v2.mol");
    expect(chemEditor.filename).toBe("lead_v2.mol");
  });

  it("writes structure files and maps 507 quota_exceeded errors", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ path: "/workspace/structures/a.mol", ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: { code: "quota_exceeded", used_bytes: 1024, quota_bytes: 1024 },
          }),
          { status: 507, headers: { "Content-Type": "application/json" } },
        ),
      );

    const res = await writeWorkspaceStructureFile({
      path: "/workspace/structures/a.mol",
      content: "MOL",
      scope: { projectId: "proj-1", sessionId: null },
    });
    expect(res.path).toBe("/workspace/structures/a.mol");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/filesystem/write",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          path: "/workspace/structures/a.mol",
          content: "MOL",
          project_id: "proj-1",
        }),
      }),
    );

    await expect(
      writeWorkspaceStructureFile({
        path: "/workspace/structures/b.mol",
        content: "MOL",
        scope: { projectId: null, sessionId: "sess-a" },
      }),
    ).rejects.toThrow();
  });

  it("marks 3D SDF/MOL sources read-only and suggests a _2d.mol copy filename to prevent overwriting 3D poses", () => {
    const sdf3d = [
      "GC1_pose",
      "  RDKit          3D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "   12.3456   -4.1200    8.9012 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "   13.1000   -4.5000    9.4000 H   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
      "> <vina_affinity>",
      "-9.2",
      "",
      "$$$$",
    ].join("\n");

    openChemEditorWithStructure({
      path: "/workspace/results/run_1/poses/GC1_THR_beta.sdf",
      content: sdf3d,
    });
    expect(chemEditor.sourceIs3d).toBe(true);
    expect(chemEditor.readOnlySource).toBe(true);
    expect(chemEditor.filename).toBe("GC1_THR_beta_2d.mol");

    // A 2D .mol file in /workspace remains directly overwritable.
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
    openChemEditorWithStructure({
      path: "/workspace/structures/flat.mol",
      content: mol2d,
    });
    expect(chemEditor.sourceIs3d).toBe(false);
    expect(chemEditor.readOnlySource).toBe(false);
    expect(chemEditor.filename).toBe("flat.mol");
  });
});
