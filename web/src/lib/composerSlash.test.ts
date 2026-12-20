import { describe, expect, it } from "vitest";
import {
  commandNeedsArgs,
  isArgPickerCommand,
  isCommandOnlyTurn,
  isImmediateUiCommand,
  parseSlashLine,
  reconcileStagedSlash,
  SLASH_COMMANDS_ENABLED,
} from "./composerSlash";

describe("slash command release gate", () => {
  it("keeps Composer / commands off until re-enabled", () => {
    expect(SLASH_COMMANDS_ENABLED).toBe(false);
  });
});

describe("parseSlashLine", () => {
  it("opens the command menu on / and prefixes", () => {
    expect(parseSlashLine("/")).toEqual({ name: "", arg: "", hasSpace: false, raw: "/" });
    expect(parseSlashLine("/hel")).toEqual({
      name: "hel",
      arg: "",
      hasSpace: false,
      raw: "/hel",
    });
    expect(parseSlashLine("/help")).toEqual({
      name: "help",
      arg: "",
      hasSpace: false,
      raw: "/help",
    });
  });

  it("opens the argument picker after a space", () => {
    expect(parseSlashLine("/skill ")).toEqual({
      name: "skill",
      arg: "",
      hasSpace: true,
      raw: "/skill ",
    });
    expect(parseSlashLine("/skill onboard")).toEqual({
      name: "skill",
      arg: "onboard",
      hasSpace: true,
      raw: "/skill onboard",
    });
  });

  it("ignores mid-line slashes and multi-line input", () => {
    expect(parseSlashLine("see /help")).toBeNull();
    expect(parseSlashLine("/help\nmore")).toBeNull();
  });
});

describe("slash command classification", () => {
  it("marks picker and immediate UI commands", () => {
    expect(isArgPickerCommand("skill")).toBe(true);
    expect(isArgPickerCommand("mcp")).toBe(false);
    expect(isArgPickerCommand("model")).toBe(true);
    expect(isArgPickerCommand("agent")).toBe(true);
    expect(isArgPickerCommand("help")).toBe(false);
    expect(isImmediateUiCommand("help")).toBe(true);
    expect(isImmediateUiCommand("skill")).toBe(false);
  });

  it("reads required args from the command schema", () => {
    expect(commandNeedsArgs({ required: ["skill_id"] })).toBe(true);
    expect(commandNeedsArgs({ required: [] })).toBe(false);
    expect(commandNeedsArgs(null)).toBe(false);
  });
});

describe("reconcileStagedSlash", () => {
  const staged = { name: "skill", raw: "/skill visualizer" };

  it("drops the staged command after the editor is cleared or overwritten", () => {
    expect(reconcileStagedSlash("", staged, null)).toBeNull();
    expect(reconcileStagedSlash("111", staged, null)).toBeNull();
    expect(
      reconcileStagedSlash("/plan", staged, { name: "plan", raw: "/plan" }),
    ).toBeNull();
  });

  it("keeps the same object while the command text is unchanged", () => {
    expect(
      reconcileStagedSlash("/skill visualizer", staged, {
        name: "skill",
        raw: "/skill visualizer",
      }),
    ).toBe(staged);
  });

  it("updates args while the user is still editing that command", () => {
    const next = { name: "skill", raw: "/skill other" };
    expect(reconcileStagedSlash("/skill other", staged, next)).toBe(next);
  });
});

describe("isCommandOnlyTurn", () => {
  it("matches hidden /mcp off against identical content", () => {
    expect(isCommandOnlyTurn("/mcp off examplehub", "/mcp off examplehub")).toBe(true);
    expect(isCommandOnlyTurn("/mcp off examplehub", "BRCA1 和 PARP1")).toBe(false);
    expect(isCommandOnlyTurn(undefined, "/mcp off examplehub")).toBe(false);
  });

  it("treats /agent <id> <task> as a normal query turn, not command-only", () => {
    expect(isCommandOnlyTurn("/agent explore", "/agent explore")).toBe(true);
    expect(isCommandOnlyTurn("/agent explore 查下 README", "/agent explore 查下 README")).toBe(
      false,
    );
  });
});
