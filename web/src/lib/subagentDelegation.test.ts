import { describe, expect, it } from "vitest";
import {
  isSubagentDelegationResult,
  mergeSubagentDetailTranscript,
  normalizeCanonicalSubagentStatus,
  parseCallSubagentDetails,
  parseSubagentDelegationResults,
  splitSubagentLatestTurn,
} from "@/lib/subagentDelegation";

describe("isSubagentDelegationResult", () => {
  it("accepts call_agent / call_subagent tool_result only", () => {
    expect(
      isSubagentDelegationResult({
        message_type: "tool_result",
        tool_name: "call_subagent",
      }),
    ).toBe(true);
    expect(
      isSubagentDelegationResult({
        message_type: "tool_result",
        display_style: "tool_result",
        tool_name: "call_agent",
      }),
    ).toBe(true);
    expect(
      isSubagentDelegationResult({
        message_type: "tool_result",
        tool_name: "delegate",
      }),
    ).toBe(true);
  });

  it("rejects the live tool_call that would become an empty「子代理」card", () => {
    expect(
      isSubagentDelegationResult({
        message_type: "tool_call",
        display_style: "tool_call",
        tool_name: "call_subagent",
      }),
    ).toBe(false);
    expect(
      isSubagentDelegationResult({
        message_type: "tool_call",
        tool_name: "call_agent",
      }),
    ).toBe(false);
    expect(
      isSubagentDelegationResult({
        message_type: "tool_result",
        tool_name: "pubmed_search",
      }),
    ).toBe(false);
  });

  it("does not emit a card when call_subagent never started a run", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "call_subagent",
        details: "",
        fallbackId: "msg_call_pending",
      }),
    ).toEqual([]);
  });

  it("does not emit a card for incomplete call_subagent arguments", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "call_subagent",
        isError: true,
        details:
          "Error: this tool call was not executed because its arguments were incomplete (output truncated or arguments could not be used).",
        fallbackId: "msg_incomplete",
        toolParams: {},
      }),
    ).toEqual([]);
    expect(
      parseSubagentDelegationResults({
        toolName: "call_agent",
        isError: true,
        details:
          "Error: this tool call was not executed because its arguments were incomplete (output truncated or arguments could not be used).",
        fallbackId: "msg_incomplete_agent",
      }),
    ).toEqual([]);
  });
});

describe("parseCallSubagentDetails", () => {
  it("expands the aggregated JSON array into per-run results", () => {
    const details = JSON.stringify(
      [
        { run_id: "run_a", agent_id: "target-discovery-expert", output: "EGFR overview" },
        { run_id: "run_b", agent_id: "clinical-lit-expert", output: "Incidence notes" },
      ],
      null,
      2,
    );
    expect(parseCallSubagentDetails(details)).toEqual([
      {
        runId: "run_a",
        agentId: "target-discovery-expert",
        output: "EGFR overview",
        status: "succeeded",
      },
      {
        runId: "run_b",
        agentId: "clinical-lit-expert",
        output: "Incidence notes",
        status: "succeeded",
      },
    ]);
  });

  it("returns null for plain markdown (call_agent style)", () => {
    expect(parseCallSubagentDetails("## EGFR findings")).toBeNull();
  });

  it("unwraps a single-task delegate JSON object payload", () => {
    const details = JSON.stringify(
      {
        run_id: "run_single_1",
        agent_id: "target-discovery-expert",
        status: "succeeded",
        output: "KRAS G12C target dossier",
      },
      null,
      2,
    );
    expect(parseCallSubagentDetails(details)).toEqual([
      {
        runId: "run_single_1",
        agentId: "target-discovery-expert",
        output: "KRAS G12C target dossier",
        status: "succeeded",
      },
    ]);
    expect(
      parseSubagentDelegationResults({
        toolName: "delegate",
        details,
        fallbackId: "msg_single",
      }),
    ).toEqual([
      {
        runId: "run_single_1",
        agentId: "target-discovery-expert",
        output: "KRAS G12C target dossier",
        status: "succeeded",
      },
    ]);
  });

  it("preserves running status for in-turn async delegate launch payloads and maps timed_out to failed", () => {
    const running = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: false,
      runId: "run_async_1",
      agentId: "clinical-literature-expert",
      status: "running",
      details: JSON.stringify({
        run_id: "run_async_1",
        agent_id: "clinical-literature-expert",
        status: "running",
        note: "Sub-agent launched in background for this turn.",
      }),
      fallbackId: "msg_async_launch",
    });
    expect(running).toEqual([
      {
        runId: "run_async_1",
        agentId: "clinical-literature-expert",
        output: "",
        status: "running",
      },
    ]);

    const timedOut = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: true,
      details: JSON.stringify({
        run_id: "run_timeout_1",
        agent_id: "worker",
        status: "timed_out",
        output: "inactivity timeout",
      }),
      fallbackId: "msg_timeout",
    });
    expect(timedOut).toEqual([
      {
        runId: "run_timeout_1",
        agentId: "worker",
        output: "inactivity timeout",
        status: "failed",
      },
    ]);
  });
});

describe("parseSubagentDelegationResults", () => {
  it("keeps call_agent as a single card keyed by run_id", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "call_agent",
        runId: "run_one",
        agentId: "worker",
        details: "answer text",
        fallbackId: "msg_fallback",
      }),
    ).toEqual([
      {
        runId: "run_one",
        agentId: "worker",
        output: "answer text",
        status: "succeeded",
      },
    ]);
  });

  it("uses slim subagent_runs when details were omitted from history", () => {
    const results = parseSubagentDelegationResults({
      toolName: "call_subagent",
      details: "4 subagent run(s)",
      fallbackId: "msg_58b080c0ca84",
      toolParams: {
        tasks: [
          { agent_id: "med-chem-expert", task: "look up" },
          { agent_id: "admet-expert", task: "check" },
        ],
      },
      subagentRuns: [
        { run_id: "run_aaa111", agent_id: "med-chem-expert", status: "succeeded" },
        { run_id: "run_bbb222", agent_id: "admet-expert", status: "succeeded" },
      ],
    });
    expect(results.map((item) => item.runId)).toEqual(["run_aaa111", "run_bbb222"]);
    expect(results.every((item) => !item.runId.includes(":"))).toBe(true);
  });

  it("does not emit a single aggregate card for call_subagent JSON", () => {
    const details = JSON.stringify([
      { run_id: "run_1", agent_id: "a", output: "one" },
      { run_id: "run_2", agent_id: "b", output: "two" },
    ]);
    const results = parseSubagentDelegationResults({
      toolName: "call_subagent",
      details,
      fallbackId: "msg_tool_result",
    });
    expect(results).toHaveLength(2);
    expect(results.map((item) => item.runId)).toEqual(["run_1", "run_2"]);
    expect(results.every((item) => item.runId !== "msg_tool_result")).toBe(true);
  });

  it("marks interrupted call_agent results as cancelled with partial output", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "call_agent",
        isError: true,
        runId: "run_x",
        agentId: "worker",
        status: "cancelled",
        details: "部分结论：优先 TGFB1",
        fallbackId: "msg_fallback",
      }),
    ).toEqual([
      {
        runId: "run_x",
        agentId: "worker",
        output: "部分结论：优先 TGFB1",
        status: "cancelled",
      },
    ]);
  });

  it("expands cancelled call_subagent from tool_params.tasks onto that turn", () => {
    const results = parseSubagentDelegationResults({
      toolName: "call_subagent",
      isError: true,
      details: "Tool execution cancelled",
      fallbackId: "msg_old_turn",
      toolParams: {
        tasks: [
          { agent_id: "target-discovery-expert", task: "a" },
          { agent_id: "pathway-mechanism-analyst", task: "b" },
        ],
      },
    });
    expect(results).toHaveLength(2);
    expect(results.map((item) => item.agentId)).toEqual([
      "target-discovery-expert",
      "pathway-mechanism-analyst",
    ]);
    expect(results.every((item) => item.status === "cancelled")).toBe(true);
    expect(results.every((item) => item.runId.startsWith("msg_old_turn:"))).toBe(true);
  });

  it("expands unified delegate tool results using summary or output", () => {
    const details = JSON.stringify([
      { run_id: "run_d1", agent_id: "explore", summary: "Found 3 files", status: "succeeded" },
      { run_id: "run_d2", agent_id: "reviewer", output: "LGTM", status: "succeeded" },
    ]);
    const results = parseSubagentDelegationResults({
      toolName: "delegate",
      details,
      fallbackId: "msg_delegate",
    });
    expect(results).toEqual([
      { runId: "run_d1", agentId: "explore", output: "Found 3 files", status: "succeeded" },
      { runId: "run_d2", agentId: "reviewer", output: "LGTM", status: "succeeded" },
    ]);
  });

  it("keeps a failed call_agent card when a worker run actually started", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "call_agent",
        isError: true,
        runId: "run_deadbeef",
        agentId: "worker",
        details: "unknown agent: worker",
        fallbackId: "msg_fail",
      }),
    ).toEqual([
      {
        runId: "run_deadbeef",
        agentId: "worker",
        output: "unknown agent: worker",
        status: "failed",
      },
    ]);
  });

  it("preserves explicit session_id for resumed delegate runs from subagent_runs and top-level data", () => {
    expect(
      parseSubagentDelegationResults({
        toolName: "delegate",
        runId: "run_resumed_2",
        agentId: "target-discovery-expert",
        sessionId: "web_sub_run_orig_1",
        status: "running",
        details: JSON.stringify({
          run_id: "run_resumed_2",
          agent_id: "target-discovery-expert",
          status: "running",
          note: "running",
        }),
        subagentRuns: [
          {
            run_id: "run_resumed_2",
            agent_id: "target-discovery-expert",
            status: "running",
            session_id: "web_sub_run_orig_1",
          },
        ],
        fallbackId: "msg_resumed",
      }),
    ).toEqual([
      {
        runId: "run_resumed_2",
        agentId: "target-discovery-expert",
        sessionId: "web_sub_run_orig_1",
        output: "",
        status: "running",
      },
    ]);
  });

  it("lets server-projected subagent_runs supersede frozen running status in raw details JSON", () => {
    const results = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: false,
      runId: "run_done_01",
      agentId: "pharmacology-safety-expert",
      status: "succeeded",
      details: JSON.stringify({
        run_id: "run_done_01",
        agent_id: "pharmacology-safety-expert",
        status: "running",
      }),
      fallbackId: "msg_hydrated",
      subagentRuns: [
        {
          run_id: "run_done_01",
          agent_id: "pharmacology-safety-expert",
          agent_name: "药理与安全专家",
          status: "succeeded",
        },
      ],
    });
    expect(results).toEqual([
      {
        runId: "run_done_01",
        agentId: "pharmacology-safety-expert",
        agentName: "药理与安全专家",
        output: "",
        status: "succeeded",
      },
    ]);
  });

  it("maps interrupted status cleanly to cancelled and preserves progress_message", () => {
    expect(normalizeCanonicalSubagentStatus("interrupted")).toBe("cancelled");
    const results = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: false,
      details: "",
      fallbackId: "msg_live_proj",
      subagentRuns: [
        {
          run_id: "run_live_5",
          agent_id: "medchem-expert",
          agent_name: "药物化学信息专家",
          status: "running",
          progress_message: {
            id: "sub_m1",
            session_id: "web_sub_run_live_5",
            message_type: "tool_result",
            tool_name: "url_fetch",
            display_content: "fetched",
          },
        },
        {
          run_id: "run_int_6",
          agent_id: "target-expert",
          status: "interrupted",
        },
      ],
    });
    expect(results[0]?.status).toBe("running");
    expect(results[0]?.agentName).toBe("药物化学信息专家");
    expect(results[0]?.progressMessage?.tool_name).toBe("url_fetch");
    expect(results[1]?.status).toBe("cancelled");
  });
});

describe("mergeSubagentDetailTranscript", () => {
  it("restores native styles so worker thinking/tools render in the detail dialog", () => {
    const fetched = [
      {
        id: "a1",
        session_id: "web_sub_run_1",
        message_type: "assistant_response",
        display_content: "EGFR notes",
        data: { reasoning_content: "scan targets" },
      },
    ];
    const live = [
      {
        id: "sys",
        session_id: "web_parent",
        message_type: "system",
        display_content: "start",
        display_style: "subagent",
        run_id: "run_1",
      },
      {
        id: "a1",
        session_id: "web_sub_run_1",
        message_type: "assistant_response",
        display_content: "EGFR notes",
        display_style: "subagent",
        run_id: "run_1",
        data: { reasoning_content: "scan targets" },
      },
      {
        id: "t1",
        session_id: "web_sub_run_1",
        message_type: "tool_result",
        display_content: "hits",
        display_style: "subagent",
        tool_name: "opentargets_search_target",
        run_id: "run_1",
      },
    ];
    const merged = mergeSubagentDetailTranscript(fetched, live);
    expect(merged.map((row) => row.id)).toEqual(["a1", "t1"]);
    expect(merged[1]?.display_style).toBe("tool_result");
  });

  it("does not coerce empty subagent_runs status to succeeded over isError or top-level failed status", () => {
    const failedByIsError = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: true,
      details: "worker crashed",
      fallbackId: "m_err",
      subagentRuns: [{ run_id: "run_e1", agent_id: "worker", status: "" }],
    });
    expect(failedByIsError).toHaveLength(1);
    expect(failedByIsError[0]?.status).toBe("failed");

    const failedByTopLevel = parseSubagentDelegationResults({
      toolName: "delegate",
      isError: false,
      status: "failed",
      details: JSON.stringify({ run_id: "run_e2", agent_id: "worker", output: "boom" }),
      fallbackId: "m_err2",
      subagentRuns: [{ run_id: "run_e2", agent_id: "worker", status: "" }],
    });
    expect(failedByTopLevel).toHaveLength(1);
    expect(failedByTopLevel[0]?.status).toBe("failed");
  });

  it("preserves canonical SYSTEM(is_error=true) rows and restores error style while skipping non-error system rows", () => {
    const fetched = [
      {
        id: "err_1",
        session_id: "web_sub_run_2",
        message_type: "system",
        display_content: "Subagent timed out due to inactivity.",
        display_style: "error",
        is_error: true,
        data: { error_code: "subagent_timeout", run_id: "run_2" },
      },
    ];
    const live = [
      {
        id: "sys_start",
        session_id: "web_parent",
        message_type: "system",
        display_content: "start",
        display_style: "subagent",
        run_id: "run_2",
      },
      {
        id: "err_live",
        session_id: "web_sub_run_2",
        message_type: "system",
        display_content: "This turn was interrupted before completing.",
        display_style: "subagent",
        is_error: true,
        run_id: "run_2",
        data: { error_code: "run_interrupted", run_id: "run_2" },
      },
    ];
    const merged = mergeSubagentDetailTranscript(fetched, live);
    expect(merged.map((row) => row.id)).toEqual(["err_1", "err_live"]);
    expect(merged[0]?.display_style).toBe("error");
    expect(merged[1]?.display_style).toBe("error");
    expect(merged[1]?.is_error).toBe(true);
  });

  it("deduplicates REST-projected and live pending tool_call rows by tool_call_id", () => {
    const fetched = [
      {
        id: "pending_tc_call_42",
        session_id: "web_sub_run_2",
        message_type: "tool_call",
        display_content: "HCC GEO diff",
        display_style: "tool_call",
        tool_name: "bash",
        tool_call_id: "call_42",
      },
    ];
    const live = [
      {
        id: "uuid_live_call_42",
        session_id: "web_sub_run_2",
        message_type: "tool_call",
        display_content: "HCC GEO diff",
        display_style: "subagent",
        tool_name: "bash",
        tool_call_id: "call_42",
      },
      {
        id: "uuid_live_call_43",
        session_id: "web_sub_run_2",
        message_type: "tool_call",
        display_content: "Second command",
        display_style: "subagent",
        tool_name: "python",
        tool_call_id: "call_43",
      },
    ];
    const merged = mergeSubagentDetailTranscript(fetched, live);
    expect(merged.map((row) => row.tool_call_id)).toEqual(["call_42", "call_43"]);
    expect(merged[1]?.display_style).toBe("tool_call");
  });
});

describe("splitSubagentLatestTurn", () => {
  it("slices after the last non-skill-restore user_input for resumed subagent transcripts", () => {
    const rows = [
      { id: "u0", session_id: "s", message_type: "user_input", display_content: "initial" },
      { id: "e1", session_id: "s", message_type: "system", display_content: "interrupted", is_error: true },
      { id: "u1", session_id: "s", message_type: "user_input", display_content: "continue" },
      {
        id: "sr",
        session_id: "s",
        message_type: "user_input",
        display_content: "",
        data: { skill_restore: true },
      },
      { id: "t1", session_id: "s", message_type: "tool_result", display_content: "done" },
    ];
    const slice = splitSubagentLatestTurn(rows);
    expect(slice.latestTurnStart).toBe(3);
    expect(slice.latestTurn.map((r) => r.id)).toEqual(["sr", "t1"]);
  });

  it("keeps full page as latestTurn when older pagination trimmed user_input", () => {
    const rows = [
      { id: "t1", session_id: "s", message_type: "tool_result", display_content: "step 1" },
      { id: "a1", session_id: "s", message_type: "assistant_response", display_content: "final" },
    ];
    const slice = splitSubagentLatestTurn(rows);
    expect(slice.latestTurnStart).toBe(0);
    expect(slice.latestTurn.map((r) => r.id)).toEqual(["t1", "a1"]);
  });
});
