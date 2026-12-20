import { describe, expect, it } from "vitest";
import { familyForModel, groupModelsByFamily, modelDescription } from "./modelPresentation";

describe("familyForModel", () => {
  it("groups a DeepSeek model by its name even when the provider is doubao", () => {
    expect(
      familyForModel({
        id: "deepseek-v4-1-flash-261214",
        display_name: "DeepSeek-V4.1-Flash",
      }).id,
    ).toBe("deepseek");
  });

  it("uses the product prefix, not a shared vendor", () => {
    expect(familyForModel({ id: "kimi-k2.6", display_name: "Kimi K2.6" }).label).toBe("Kimi");
    expect(familyForModel({ id: "doubao-seed-2-1-pro-260628", display_name: "Doubao-Seed-2.1-pro" }).id).toBe(
      "doubao",
    );
    expect(familyForModel({ id: "qwen3.8-max", display_name: "Qwen 3.8 Max" }).id).toBe("qwen");
    expect(familyForModel({ id: "mimo-v2.6-flash", display_name: "MiMo-V2.6-Flash" }).id).toBe("mimo");
    expect(familyForModel({ id: "hy4", display_name: "Hy4" })).toMatchObject({
      id: "hunyuan",
      label: "Hunyuan",
      logo: "/model-logos/hunyuan.svg",
    });
    expect(familyForModel({ id: "minimax-m4", display_name: "MiniMax-M4" })).toMatchObject({
      id: "minimax",
      label: "MiniMax",
      logo: "/model-logos/minimax.svg",
    });
    expect(
      familyForModel({
        id: "personal:minimax-m3.1-flash",
        model_id: "minimax-m3.1-flash",
        display_name: "MiniMax-M3.1-Flash",
      }),
    ).toMatchObject({
      id: "minimax",
      label: "MiniMax",
      logo: "/model-logos/minimax.svg",
    });
    expect(
      familyForModel({
        id: "personal:gemini-4-hydrogen",
        model_id: "gemini-4-hydrogen",
        display_name: "Gemini 4 Hydrogen",
      }),
    ).toMatchObject({
      id: "gemini",
      label: "Gemini",
      logo: "/model-logos/gemini.svg",
    });
    expect(
      familyForModel({
        id: "personal:vertex-gpt-6.2-sol",
        model_id: "vertex-gpt-6.2-sol",
        display_name: "GPT-6.2 Sol (Google Cloud)",
      }),
    ).toMatchObject({
      id: "openai",
      label: "OpenAI",
      logo: "/model-logos/openai.svg",
    });
    expect(
      familyForModel({
        id: "personal:custom-openai:abc:claude-opus-5-5",
        model_id: "claude-opus-5-5",
        display_name: "Claude Opus 5.5",
      }),
    ).toMatchObject({
      id: "claude",
      label: "Claude",
      logo: "/model-logos/claude.svg",
    });
  });
});

describe("modelDescription", () => {
  it("resolves descriptions across personal, custom endpoint, and vertex prefixes", () => {
    expect(modelDescription("gemini-4-hydrogen")).not.toBe("");
    expect(modelDescription("personal:gemini-4-hydrogen")).toBe(modelDescription("gemini-4-hydrogen"));
    expect(modelDescription("personal:vertex-claude-opus-5-5")).toBe(
      modelDescription("claude-opus-5-5"),
    );
    expect(modelDescription("personal:custom-openai:deadbeef1234:gpt-6.2-astra")).toBe(
      modelDescription("gpt-6.2-astra"),
    );
    expect(modelDescription("minimax-m4")).not.toBe("");
    expect(modelDescription("minimax-m3.1-flash")).not.toBe("");
    expect(modelDescription("personal:minimax-m3.1-flash")).toBe(
      modelDescription("minimax-m3.1-flash"),
    );
    expect(modelDescription("personal:custom-openai:deadbeef1234:minimax-m4")).toBe(
      modelDescription("minimax-m4"),
    );
  });
});

describe("groupModelsByFamily", () => {
  it("keeps a fixed family order and does not split DeepSeek across vendors", () => {
    const groups = groupModelsByFamily([
      { id: "doubao-seed-2-1-pro-260628", display_name: "Doubao-Seed-2.1-pro" },
      { id: "deepseek-v4-1-flash-261214", display_name: "DeepSeek-V4.1-Flash" },
      { id: "kimi-k3", display_name: "Kimi K3" },
      { id: "deepseek-flash", display_name: "DeepSeek-V4.1-Flash" },
    ]);
    expect(groups.map((group) => group.family.id)).toEqual(["deepseek", "kimi", "doubao"]);
    expect(groups[0].list.map((model) => model.id)).toEqual([
      "deepseek-v4-1-flash-261214",
      "deepseek-flash",
    ]);
  });
});
