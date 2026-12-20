import { describe, expect, it } from "vitest";
import { isPublicAuthPath } from "./publicPaths";

describe("publicPaths", () => {
  it("treats the brand home and login as public", () => {
    expect(isPublicAuthPath("/")).toBe(true);
    expect(isPublicAuthPath("/login")).toBe(true);
    expect(isPublicAuthPath("/login/")).toBe(true);
    expect(isPublicAuthPath("/assistant")).toBe(false);
    expect(isPublicAuthPath("/assistant/")).toBe(false);
    expect(isPublicAuthPath("/projects")).toBe(false);
  });
});
