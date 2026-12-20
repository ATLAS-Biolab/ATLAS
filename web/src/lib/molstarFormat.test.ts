import { describe, expect, it } from "vitest";
import { isMolstarExtension, molstarFormatFromExt } from "@/lib/molstarFormat";
import { previewKindFromPath } from "@/lib/previewKind";

describe("molstarFormatFromExt", () => {
  it("maps phase-1 structure formats", () => {
    expect(molstarFormatFromExt("mol2")).toEqual({
      kind: "structure",
      format: "mol2",
      isBinary: false,
    });
    expect(molstarFormatFromExt("pdbqt")).toEqual({
      kind: "structure",
      format: "pdbqt",
      isBinary: false,
    });
    expect(molstarFormatFromExt("gro")).toEqual({
      kind: "structure",
      format: "gro",
      isBinary: false,
    });
    expect(molstarFormatFromExt("pqr")).toMatchObject({ kind: "structure", format: "pdb" });
    expect(molstarFormatFromExt("xyz")).toMatchObject({ kind: "structure", format: "xyz" });
  });

  it("maps phase-1 volume formats", () => {
    expect(molstarFormatFromExt("mrc")).toEqual({
      kind: "volume",
      format: "ccp4",
      isBinary: true,
    });
    expect(molstarFormatFromExt("map")).toMatchObject({ kind: "volume", format: "ccp4" });
    expect(molstarFormatFromExt("dx")).toEqual({
      kind: "volume",
      format: "dx",
      isBinary: false,
    });
    expect(molstarFormatFromExt("cube")).toEqual({
      kind: "volume",
      format: "cube",
      isBinary: false,
    });
  });

  it("routes new extensions through protein preview kind", () => {
    for (const name of [
      "a.mol2",
      "a.pdbqt",
      "a.gro",
      "a.pqr",
      "a.mrc",
      "a.dx",
      "a.cube",
      "a.xyz",
    ]) {
      expect(previewKindFromPath(name)).toBe("protein");
      expect(isMolstarExtension(name.slice(name.lastIndexOf(".") + 1))).toBe(true);
    }
  });
});
