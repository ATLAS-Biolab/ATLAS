import { describe, expect, it } from "vitest";
import { adminUserName } from "./adminUserDisplay";

describe("adminUserName", () => {
  it("prefers nickname over username", () => {
    expect(adminUserName({ nickname: "Dr. Lin", username: "u914f8c5c5a" })).toBe("Dr. Lin");
  });

  it("falls back to username when nickname is blank", () => {
    expect(adminUserName({ nickname: "   ", username: "LP12138" })).toBe("LP12138");
    expect(adminUserName({ nickname: null, username: "LP12138" })).toBe("LP12138");
  });

  it("returns fallback when both nickname and username are missing", () => {
    expect(adminUserName({ nickname: "", username: "" })).toBe("—");
    expect(adminUserName(null)).toBe("—");
    expect(adminUserName(undefined, "?")).toBe("?");
  });
});
