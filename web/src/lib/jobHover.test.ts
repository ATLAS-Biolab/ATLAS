import { describe, expect, it } from "vitest";
import {
  formatJobInputValue,
  jobDisplayName,
  jobInputEntries,
  placeHoverBeside,
} from "./jobHover";

describe("jobDisplayName", () => {
  it("prefers app over job_name", () => {
    expect(jobDisplayName({ app: "autodock-vina", job_name: "dock", job_id: "j1" })).toBe(
      "autodock-vina",
    );
    expect(jobDisplayName({ job_name: "bash_ab12", job_id: "bash_ab12" })).toBe("bash_ab12");
    expect(jobDisplayName({ job_id: "job_9" })).toBe("job_9");
  });
});

describe("jobInputEntries", () => {
  it("drops internal keys and empty values", () => {
    expect(
      jobInputEntries({
        ligand: "mol.pdbqt",
        output_dir: "/workspace/out",
        dest: "cpu",
        mode: "single",
        note: "",
      }),
    ).toEqual([
      { key: "ligand", value: "mol.pdbqt" },
      { key: "mode", value: "single" },
    ]);
  });

  it("stringifies nested values", () => {
    expect(formatJobInputValue({ cx: 1, cy: 2 })).toBe('{"cx":1,"cy":2}');
    expect(jobInputEntries({ box: { cx: 10 } })).toEqual([{ key: "box", value: '{"cx":10}' }]);
  });
});

describe("placeHoverBeside", () => {
  it("opens to the right when there is room", () => {
    const pos = placeHoverBeside(
      { top: 200, bottom: 240, left: 800, right: 1080 },
      { width: 1440, height: 900 },
      { width: 320, height: 200 },
    );
    expect(pos.left).toBe(1088);
    expect(pos.top).toBe(200);
  });

  it("flips left when the right side is tight", () => {
    const pos = placeHoverBeside(
      { top: 120, bottom: 160, left: 1100, right: 1400 },
      { width: 1440, height: 900 },
      { width: 320, height: 200 },
    );
    expect(pos.left).toBe(1100 - 8 - 320);
  });

  it("clamps near the viewport bottom", () => {
    const pos = placeHoverBeside(
      { top: 820, bottom: 860, left: 40, right: 300 },
      { width: 1440, height: 900 },
      { width: 320, height: 220 },
    );
    expect(pos.top).toBe(900 - 220 - 8);
    expect(pos.maxHeight).toBeGreaterThan(0);
  });
});
