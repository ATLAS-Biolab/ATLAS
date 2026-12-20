import { describe, expect, it } from "vitest";
import { isMolStructurePath } from "./useMolPreviewPanel";

describe("isMolStructurePath", () => {
  it("accepts polymer/ligand structure files", () => {
    expect(isMolStructurePath("/workspace/9J0B.pdb")).toBe(true);
    expect(isMolStructurePath("complex.cif")).toBe(true);
  });

  it("rejects volume maps so the sequence strip is not offered", () => {
    expect(isMolStructurePath("/workspace/map.mrc")).toBe(false);
    expect(isMolStructurePath("density.ccp4")).toBe(false);
  });
});
