import { describe, expect, it } from "vitest";
import { convertV3000ToV2000, isV3000Molfile } from "@/lib/molfileCompat";

const BENZENE_V3000 = [
  "",
  "  -INDIGO-12012600072D",
  "",
  "  0  0  0  0  0  0  0  0  0  0  0 V3000",
  "M  V30 BEGIN CTAB",
  "M  V30 COUNTS 6 6 0 0 0",
  "M  V30 BEGIN ATOM",
  "M  V30 1 C 5.76019 -5.95027 0.0 0",
  "M  V30 2 C 7.48981 -5.94979 0.0 0",
  "M  V30 3 C 6.62664 -5.45036 0.0 0",
  "M  V30 4 C 7.48981 -6.95033 0.0 0",
  "M  V30 5 C 5.76019 -6.95482 0.0 0",
  "M  V30 6 O 6.62882 -7.44964 0.0 0 CHG=-1",
  "M  V30 END ATOM",
  "M  V30 BEGIN BOND",
  "M  V30 1 2 3 1",
  "M  V30 2 1 1 5 CFG=1",
  "M  V30 3 2 5 6",
  "M  V30 4 1 6 4 CFG=3",
  "M  V30 5 2 4 2",
  "M  V30 6 1 2 3",
  "M  V30 END BOND",
  "M  V30 END CTAB",
  "M  END",
].join("\n");

describe("molfileCompat", () => {
  it("detects V3000 molfiles and skips already-V2000 input", () => {
    expect(isV3000Molfile(BENZENE_V3000)).toBe(true);
    const v2000 = "mol\n  RDKit\n\n  1  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n";
    expect(isV3000Molfile(v2000)).toBe(false);
    expect(convertV3000ToV2000(v2000)).toBeNull();
  });

  it("converts Indigo V3000 molfile to standard V2000 with charges and stereo wedges", () => {
    const out = convertV3000ToV2000(BENZENE_V3000);
    expect(out).not.toBeNull();
    const lines = out!.split("\n");
    expect(lines[3]).toBe("  6  6  0  0  0  0  0  0  0  0999 V2000");
    // Atom 1 coordinates and element
    expect(lines[4]).toContain("5.7602");
    expect(lines[4]).toContain("-5.9503");
    expect(lines[4]).toContain(" C ");
    // Atom 6 is O with M  CHG line
    expect(lines[9]).toContain(" O ");
    // Bond 2 CFG=1 -> stereo 1; Bond 4 CFG=3 -> stereo 6
    expect(lines[11]).toBe("  1  5  1  1  0  0  0");
    expect(lines[13]).toBe("  6  4  1  6  0  0  0");
    expect(out).toContain("M  CHG  1   6  -1");
    expect(lines[lines.length - 1]).toBe("M  END");
  });

  it("converts multi-record V3000 SDF preserving record delimiters", () => {
    const sdf = `${BENZENE_V3000}\n$$$$\n${BENZENE_V3000}\n$$$$\n`;
    const out = convertV3000ToV2000(sdf);
    expect(out).not.toBeNull();
    expect(out!.match(/999 V2000/g)).toHaveLength(2);
    expect(out!.match(/^\$\$\$\$$/gm)).toHaveLength(2);
  });
});
