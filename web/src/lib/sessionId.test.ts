import { describe, expect, it } from "vitest";
import { isUserFacingChatSessionId, subagentTranscriptSessionId } from "@/lib/sessionId";

describe("isUserFacingChatSessionId", () => {
  it("accepts primary web_* hex ids", () => {
    expect(isUserFacingChatSessionId("web_abcdef012345")).toBe(true);
  });

  it("rejects sub-agent and team internal ids", () => {
    expect(isUserFacingChatSessionId("web_sub_run_abc123")).toBe(false);
    expect(isUserFacingChatSessionId("web_coord_team1")).toBe(false);
    expect(isUserFacingChatSessionId("web_teamrun1_researcher")).toBe(false);
  });
});

describe("subagentTranscriptSessionId", () => {
  it("prefixes persisted run ids", () => {
    expect(subagentTranscriptSessionId("run_abcdef012345")).toBe("web_sub_run_abcdef012345");
  });

  it("does not double-prefix", () => {
    expect(subagentTranscriptSessionId("web_sub_run_abcdef012345")).toBe(
      "web_sub_run_abcdef012345",
    );
  });

  it("rejects synthetic msgId:agent fallbacks", () => {
    expect(subagentTranscriptSessionId("msg_58b080c0ca84:med-chem-expert")).toBe("");
  });
});
