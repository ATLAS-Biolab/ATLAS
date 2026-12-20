import { describe, expect, it } from "vitest";
import { cycleChoice } from "./cycleChoice";

describe("cycleChoice", () => {
  const cats = ["all", "workspace", "skill", "agent", "connector"] as const;

  it("moves right and wraps to the first item", () => {
    expect(cycleChoice(cats, "all", 1)).toBe("workspace");
    expect(cycleChoice(cats, "connector", 1)).toBe("all");
  });

  it("moves left and wraps to the last item", () => {
    expect(cycleChoice(cats, "workspace", -1)).toBe("all");
    expect(cycleChoice(cats, "all", -1)).toBe("connector");
  });
});
