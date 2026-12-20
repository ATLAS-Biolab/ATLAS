import { describe, expect, it } from "vitest";
import { resourceKindIcon } from "./resourceKindIcon";

describe("resourceKindIcon", () => {
  it("matches sidebar / system icons for mention types", () => {
    expect(resourceKindIcon("skill")).toBe("i-skill");
    expect(resourceKindIcon("agent_profile")).toBe("i-bot");
    expect(resourceKindIcon("mcp_server")).toBe("i-mcp");
    expect(resourceKindIcon("plugin")).toBe("i-mcp");
    expect(resourceKindIcon("database")).toBe("i-db");
    expect(resourceKindIcon("http_api")).toBe("i-globe");
    expect(resourceKindIcon("workspace_path")).toBe("i-drive");
    expect(resourceKindIcon("team_profile")).toBe("i-users");
    expect(resourceKindIcon("software_package")).toBe("i-cpu");
    expect(resourceKindIcon("compute_host")).toBe("i-compute-host");
  });

  it("falls back for unknown kinds", () => {
    expect(resourceKindIcon(undefined)).toBe("i-layers");
    expect(resourceKindIcon("other")).toBe("i-layers");
  });
});
