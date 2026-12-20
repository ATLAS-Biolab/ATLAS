import { describe, expect, it } from "vitest";
import { originFromForkedFrom } from "./skillFork";

describe("originFromForkedFrom", () => {
  it("parses public and community provenance", () => {
    expect(originFromForkedFrom("public/onboard@1.0.0")).toEqual({
      layer: "platform",
      skillId: "onboard",
      version: "1.0.0",
    });
    expect(originFromForkedFrom("community/share-deck@1.2.0")).toEqual({
      layer: "community",
      skillId: "share-deck",
      version: "1.2.0",
    });
  });

  it("returns null for missing or malformed values", () => {
    expect(originFromForkedFrom(null)).toBeNull();
    expect(originFromForkedFrom("onboard")).toBeNull();
  });
});
