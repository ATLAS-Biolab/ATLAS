import { afterEach, describe, expect, it } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import {
  formatSubagentStepProgress,
  formatToolDisplayName,
  isSilentStatusTool,
  resolveDisplayToolName,
  resolveToolDisplayMeta,
  toolNowLabel,
} from "./toolDisplay";

describe("toolDisplay", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("formats legacy mcp__<group>__<tool> keys as <group>:<tool>", () => {
    expect(formatToolDisplayName("mcp__example__create_task")).toBe("example:create_task");
    expect(formatToolDisplayName("mcp__examplehub__examplehub_ask")).toBe(
      "examplehub:examplehub_ask",
    );
    expect(formatToolDisplayName("example:list_projects")).toBe("example:list_projects");
    expect(formatToolDisplayName("file_read")).toBe("file_read");
    expect(formatToolDisplayName("")).toBe("");
  });

  it("unwraps tool_call messages from data.deferred_tool, data.tool_params, or raw tool_params", () => {
    expect(
      resolveDisplayToolName({
        tool_name: "tool_call",
        data: { deferred_tool: "example:list_projects" },
      }),
    ).toBe("example:list_projects");

    expect(
      resolveDisplayToolName({
        tool_name: "tool_call",
        data: { tool_params: { name: "mcp__example__get_task" } },
      }),
    ).toBe("example:get_task");

    expect(
      resolveDisplayToolName({
        tool_name: "tool_call",
        tool_params: JSON.stringify({ name: "examplehub:examplehub_ask", remark: "ask" }),
      }),
    ).toBe("examplehub:examplehub_ask");

    expect(
      resolveDisplayToolName({
        tool_name: "mcp__docs__read_page",
      }),
    ).toBe("docs:read_page");
  });

  it("never leaks raw built-in tool names and maps skill_publish separately from skill_get", () => {
    setLocalePreference("zh-CN");
    const builtins = [
      "ask_user",
      "chat_ui",
      "todo_write",
      "tool_call",
      "skill_publish",
      "skill_get",
      "package_list",
      "shared_publish",
      "list_agents",
      "viz_help",
      "expand_tool_result",
      "hpc_list",
      "hpc_submit",
      "hpc_status",
      "hpc_cancel",
      "ssh_hosts",
      "ssh_exec",
      "ssh_submit",
      "ssh_job",
      "ssh_sync",
      "chem.parse",
      "bio.target_lookup",
      "lit.search",
      "dock.run",
      "session_read",
      "run_read",
      "review_suggest",
    ];
    for (const name of builtins) {
      const nowLabel = toolNowLabel(name);
      const doneLabel = resolveToolDisplayMeta(name, false).label;
      expect(nowLabel).not.toContain(name);
      expect(doneLabel).not.toContain(name);
      expect(nowLabel).not.toContain("调用 ");
    }
    expect(toolNowLabel("skill_publish")).toBe("发布技能");
    expect(toolNowLabel("skill_get")).toBe("查阅技能");
    expect(isSilentStatusTool("ask_user")).toBe(true);
    expect(isSilentStatusTool("chat_ui")).toBe(true);
    expect(isSilentStatusTool("todo_write")).toBe(true);
    expect(isSilentStatusTool("tool_call")).toBe(true);
    expect(isSilentStatusTool("memory_remember")).toBe(true);
    expect(isSilentStatusTool("file_read")).toBe(false);
  });

  it("formats subagent progress lines with localized labels instead of raw tool names", () => {
    setLocalePreference("zh-CN");
    const line = formatSubagentStepProgress({
      id: "m1",
      session_id: "web_sub_1",
      message_type: "tool_result",
      tool_name: "web_search",
      display_content: "TIMP1 fibrosis clinical trials",
    });
    expect(line).toBe("已搜索网页 · TIMP1 fibrosis clinical trials");
    expect(line).not.toContain("web_search");

    expect(
      formatSubagentStepProgress({
        id: "m2",
        session_id: "web_sub_1",
        message_type: "tool_call",
        tool_name: "todo_write",
        display_content: "update todos",
      }),
    ).toBe("");
  });
});
