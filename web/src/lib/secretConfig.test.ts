import { describe, expect, it } from "vitest";
import { secretConfigured, secretPatchValue } from "./secretConfig";

describe("secretPatchValue", () => {
  it("empty input means leave unchanged (no request)", () => {
    expect(secretPatchValue("")).toEqual({ send: false });
  });

  it("non-empty input is sent verbatim as the override", () => {
    expect(secretPatchValue("new-secret")).toEqual({ send: true, value: "new-secret" });
  });

  it("whitespace-only input is sent verbatim (backend defines empty as exactly '')", () => {
    expect(secretPatchValue("  ")).toEqual({ send: true, value: "  " });
  });

  it("clear sends null regardless of input", () => {
    expect(secretPatchValue("typed", { clear: true })).toEqual({ send: true, value: null });
    expect(secretPatchValue("", { clear: true })).toEqual({ send: true, value: null });
  });
});

describe("secretConfigured", () => {
  it("masked snapshot value counts as configured", () => {
    expect(secretConfigured("********")).toBe(true);
  });

  it("empty string means not configured", () => {
    expect(secretConfigured("")).toBe(false);
  });

  it("missing values mean not configured", () => {
    expect(secretConfigured(undefined)).toBe(false);
    expect(secretConfigured(null)).toBe(false);
  });
});
