import { describe, expect, it } from "vitest";
import { shikiLangFromExt, shikiLangFromPath } from "@/lib/codeLanguage";

describe("codeLanguage", () => {
  it("maps common extensions", () => {
    expect(shikiLangFromExt("py")).toBe("python");
    expect(shikiLangFromExt("ts")).toBe("typescript");
    expect(shikiLangFromExt("tsx")).toBe("tsx");
    expect(shikiLangFromExt("json")).toBe("json");
    expect(shikiLangFromExt("yml")).toBe("yaml");
  });

  it("maps special filenames", () => {
    expect(shikiLangFromPath("/workspace/Dockerfile")).toBe("dockerfile");
    expect(shikiLangFromPath("/workspace/Makefile")).toBe("makefile");
    expect(shikiLangFromPath("/workspace/CMakeLists.txt")).toBe("cmake");
  });

  it("falls back to plaintext", () => {
    expect(shikiLangFromExt("unknownext")).toBe("plaintext");
    expect(shikiLangFromPath("/workspace/notes")).toBe("plaintext");
  });
});
