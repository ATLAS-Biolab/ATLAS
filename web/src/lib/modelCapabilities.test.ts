import { describe, expect, it } from "vitest";
import { selectionAcceptsImages } from "./modelCapabilities";

const models = [
  { id: "text-only", input_modalities: ["text"] },
  { id: "vision", input_modalities: ["text", "image"] },
  { id: "undeclared" },
];

describe("selectionAcceptsImages", () => {
  it("lets Auto and unknown ids through (router / provider decide)", () => {
    expect(selectionAcceptsImages("auto", models)).toBe(true);
    expect(selectionAcceptsImages("", models)).toBe(true);
    expect(selectionAcceptsImages("missing", models)).toBe(true);
  });

  it("treats an empty declaration as unknown, not unsupported", () => {
    expect(selectionAcceptsImages("undeclared", models)).toBe(true);
  });

  it("blocks only models that explicitly omit image", () => {
    expect(selectionAcceptsImages("text-only", models)).toBe(false);
    expect(selectionAcceptsImages("vision", models)).toBe(true);
  });
});
