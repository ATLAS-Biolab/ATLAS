import { describe, expect, it } from "vitest";
import {
  alignAutoChemFilename,
  analyzeKetDocument,
  build2dCopyFilename,
  buildChemComposerSummary,
  buildChemTargetPath,
  defaultChemFilename,
  guessChemModeFromPath,
  hashKetSnapshot,
  inspectMolfile3d,
  isAutoChemFilename,
  isChem2dOnlyExtension,
  isChemEditablePath,
  isReadOnlyWorkspacePath,
  sanitizeChemFilename,
  splitSdfRecords,
} from "@/lib/chemEditor";

describe("chemEditor helpers", () => {
  it("recognizes editable and 2D-only chemical extensions", () => {
    expect(isChemEditablePath("/workspace/lead.mol")).toBe(true);
    expect(isChemEditablePath("/workspace/lib.sdf")).toBe(true);
    expect(isChemEditablePath("/workspace/peptide.ket")).toBe(true);
    expect(isChemEditablePath("/workspace/step.rxn")).toBe(true);
    expect(isChemEditablePath("/workspace/seq.helm")).toBe(true);
    expect(isChemEditablePath("/workspace/protein.pdb")).toBe(false);

    expect(isChem2dOnlyExtension("ket")).toBe(true);
    expect(isChem2dOnlyExtension("rxn")).toBe(true);
    expect(isChem2dOnlyExtension("mol")).toBe(false);
    expect(isChem2dOnlyExtension("sdf")).toBe(false);
  });

  it("matches backend read-only virtual roots", () => {
    expect(isReadOnlyWorkspacePath("/shared/lead.mol")).toBe(true);
    expect(isReadOnlyWorkspacePath("/public/ref.sdf")).toBe(true);
    expect(isReadOnlyWorkspacePath("/skills/demo/a.mol")).toBe(true);
    expect(isReadOnlyWorkspacePath("/workspace/structures/a.mol")).toBe(false);
  });

  it("analyzes KET JSON across empty, small molecule, reaction, and macromolecule states", () => {
    expect(analyzeKetDocument("")).toEqual({ empty: true, kind: "molecule" });
    expect(analyzeKetDocument(JSON.stringify({ root: { nodes: [] } }))).toEqual({
      empty: true,
      kind: "molecule",
    });
    expect(
      analyzeKetDocument(
        JSON.stringify({
          root: { nodes: [{ $ref: "mol0" }] },
          mol0: { type: "molecule", atoms: [{ label: "C" }] },
        }),
      ),
    ).toEqual({ empty: false, kind: "molecule" });
    expect(
      analyzeKetDocument(
        JSON.stringify({
          root: { nodes: [{ $ref: "mol0" }, { $ref: "rxnArrow0" }] },
          mol0: { type: "molecule" },
          rxnArrow0: { type: "rxnArrow" },
        }),
      ),
    ).toEqual({ empty: false, kind: "reaction" });
    expect(
      analyzeKetDocument(
        JSON.stringify({
          root: { nodes: [{ $ref: "mol0" }, { $ref: "monomer0" }] },
          mol0: { type: "molecule" },
          monomer0: { type: "monomer", templateId: "A___Alanine" },
        }),
      ),
    ).toEqual({ empty: false, kind: "macromolecule" });
  });

  it("sanitizes filenames and routes writable vs read-only save targets", () => {
    expect(defaultChemFilename("molecule", new Date(2026, 10, 29, 9, 5, 3))).toBe(
      "molecule_20261129_090503.mol",
    );
    expect(defaultChemFilename("reaction", new Date(2026, 10, 29, 9, 5, 3))).toBe(
      "reaction_20261129_090503.rxn",
    );
    expect(defaultChemFilename("macromolecule", new Date(2026, 10, 29, 9, 5, 3))).toBe(
      "macromolecule_20261129_090503.ket",
    );
    expect(
      defaultChemFilename(
        "molecule",
        new Date(2026, 10, 29, 9, 5, 3),
        new Set(["molecule_20261129_090503.mol"]),
      ),
    ).toBe("molecule_20261129_090503_2.mol");

    expect(isAutoChemFilename("molecule_20261129_090503.mol")).toBe(true);
    expect(isAutoChemFilename("macromolecule_20261129_090503_2.ket")).toBe(true);
    expect(isAutoChemFilename("aspirin.mol")).toBe(false);

    expect(alignAutoChemFilename("molecule_20261129_090503.mol", "macromolecule", "ket")).toBe(
      "macromolecule_20261129_090503.ket",
    );
    expect(alignAutoChemFilename("molecule_20261129_090503.mol", "reaction", "rxn")).toBe(
      "reaction_20261129_090503.rxn",
    );
    expect(alignAutoChemFilename("aspirin.mol", "macromolecule", "ket")).toBe("aspirin.ket");

    expect(sanitizeChemFilename("../evil/lead.mol", "mol")).toBe("lead.mol");
    expect(sanitizeChemFilename("adc_draft.mol", "ket")).toBe("adc_draft.ket");
    expect(sanitizeChemFilename("aspirin", "mol")).toBe("aspirin.mol");

    expect(
      buildChemTargetPath("lead.mol", {
        sourcePath: "/workspace/series/lead.mol",
        targetExt: "mol",
      }),
    ).toBe("/workspace/series/lead.mol");
    expect(
      buildChemTargetPath("lead.mol", {
        sourcePath: "/shared/lead.mol",
        targetExt: "mol",
      }),
    ).toBe("/workspace/structures/lead.mol");
    expect(
      buildChemTargetPath("lead_v2.mol", {
        sourcePath: "/workspace/series/lead.mol",
        saveAs: true,
        targetExt: "mol",
      }),
    ).toBe("/workspace/structures/lead_v2.mol");
  });

  it("formats Composer summaries, hashes KET deterministically, and detects mode", () => {
    expect(buildChemComposerSummary({ summaryLabel: "SMILES", summaryValue: "CCO" })).toBe(
      "SMILES: CCO",
    );
    expect(buildChemComposerSummary({ summaryLabel: "HELM", summaryValue: "  " })).toBe("");
    expect(hashKetSnapshot('{"a":1}')).toBe(hashKetSnapshot('  {"a":1}\n'));
    expect(hashKetSnapshot('{"a":1}')).not.toBe(hashKetSnapshot('{"a":2}'));
    expect(guessChemModeFromPath("/workspace/p.helm")).toBe("macro");
    expect(guessChemModeFromPath("/workspace/p.txt", "PEPTIDE1{A.G.K}$$$$")).toBe("macro");
    expect(guessChemModeFromPath("/workspace/lead.mol")).toBe("micro");
  });

  it("splits multi-molecule SDF files cleanly and respects truncation cap", () => {
    const sdf = [
      "Aspirin\n  RDKit\n\n  1  0  0\nM  END\n> <ID>\n1\n\n$$$$",
      "Caffeine\n  RDKit\n\n  1  0  0\nM  END\n> <ID>\n2\n\n$$$$",
      "\n  RDKit\n\n  1  0  0\nM  END\n$$$$",
    ].join("\n");

    const all = splitSdfRecords(sdf);
    expect(all.total).toBe(3);
    expect(all.truncated).toBe(false);
    expect(all.records.map((r) => r.title)).toEqual(["Aspirin", "Caffeine", "#3"]);
    expect(all.records[0].molblock).toContain("M  END");
    expect(all.records[0].molblock).not.toContain("> <ID>");

    const capped = splitSdfRecords(sdf, 2);
    expect(capped.total).toBe(3);
    expect(capped.truncated).toBe(true);
    expect(capped.records).toHaveLength(2);
  });

  it("detects 3D vs 2D V2000/V3000 molfiles, explicit hydrogens, and size cap", () => {
    const mol2d = [
      "Benzene",
      "  Ketcher 2D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "    1.4000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");
    expect(inspectMolfile3d(mol2d)).toEqual({
      isMolfile: true,
      is3d: false,
      atomCount: 2,
      hasExplicitHydrogens: false,
      shouldAutoClean2d: false,
    });

    const mol3dWithH = [
      "GC1_pose",
      "  RDKit          3D",
      "",
      "  2  1  0  0  0  0  0  0  0  0999 V2000",
      "   12.3456   -4.1200    8.9012 C   0  0  0  0  0  0  0  0  0  0  0  0",
      "   13.1000   -4.5000    9.4000 H   0  0  0  0  0  0  0  0  0  0  0  0",
      "  1  2  1  0  0  0  0",
      "M  END",
    ].join("\n");
    expect(inspectMolfile3d(mol3dWithH)).toEqual({
      isMolfile: true,
      is3d: true,
      atomCount: 2,
      hasExplicitHydrogens: true,
      shouldAutoClean2d: true,
    });

    const mol3dV3000 = [
      "V3K",
      "  RDKit          3D",
      "",
      "  0  0  0  0  0  0  0  0  0  0999 V3000",
      "M  V30 BEGIN CTAB",
      "M  V30 COUNTS 2 1 0 0 0",
      "M  V30 BEGIN ATOM",
      "M  V30 1 C 1.0 2.0 3.5 0",
      "M  V30 2 O 2.2 2.0 3.5 0",
      "M  V30 END ATOM",
      "M  V30 BEGIN BOND",
      "M  V30 1 1 1 2",
      "M  V30 END BOND",
      "M  V30 END CTAB",
      "M  END",
    ].join("\n");
    expect(inspectMolfile3d(mol3dV3000)).toEqual({
      isMolfile: true,
      is3d: true,
      atomCount: 2,
      hasExplicitHydrogens: false,
      shouldAutoClean2d: true,
    });

    // Oversized 3D structure (>200 atoms): still flagged as 3D (anti-overwrite) but skips auto-clean.
    const bigAtoms = Array.from({ length: 205 }, (_, i) => `M  V30 ${i + 1} C 0 0 2.5 0`);
    const big3d = [
      "Big",
      "  RDKit 3D",
      "",
      "  0  0  0  0  0  0  0  0  0  0999 V3000",
      "M  V30 BEGIN CTAB",
      "M  V30 BEGIN ATOM",
      ...bigAtoms,
      "M  V30 END ATOM",
      "M  V30 END CTAB",
      "M  END",
    ].join("\n");
    const bigInfo = inspectMolfile3d(big3d);
    expect(bigInfo.is3d).toBe(true);
    expect(bigInfo.atomCount).toBe(205);
    expect(bigInfo.shouldAutoClean2d).toBe(false);

    // Quoted V3000 atom list containing spaces must not shift coordinate columns.
    const mol3dQuoted = [
      "V3K_QUOTED",
      "  RDKit          3D",
      "",
      "  0  0  0  0  0  0  0  0  0  0999 V3000",
      "M  V30 BEGIN CTAB",
      "M  V30 COUNTS 1 0 0 0 0",
      "M  V30 BEGIN ATOM",
      'M  V30 1 "[C, N]" 1.0 2.0 3.5 0',
      "M  V30 END ATOM",
      "M  V30 END CTAB",
      "M  END",
    ].join("\n");
    expect(inspectMolfile3d(mol3dQuoted).is3d).toBe(true);

    // Non-molfile inputs return isMolfile = false.
    expect(inspectMolfile3d("Cc1ccccc1").isMolfile).toBe(false);
    expect(inspectMolfile3d("$RXN\n\n").isMolfile).toBe(false);

    expect(build2dCopyFilename("/workspace/results/r1/poses/GC1_THR_beta.sdf")).toBe(
      "GC1_THR_beta_2d.mol",
    );
    // Never return the exact same filename as a 3D source already ending with `_2d.mol`.
    expect(build2dCopyFilename("lead_2d.mol")).toBe("lead_2d_copy.mol");
    expect(build2dCopyFilename("lead.mol", "lead_2d.mol")).toBe("lead_2d_copy.mol");
  });
});
