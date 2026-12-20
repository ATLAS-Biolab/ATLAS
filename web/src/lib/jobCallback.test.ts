import { describe, expect, it } from "vitest";
import { formLeftBlankByLaterCycle, isJobCallbackNotice } from "./jobCallback";
import type { DisplayMessage } from "@/types/message";

function msg(partial: Partial<DisplayMessage>): DisplayMessage {
  return {
    id: "m1",
    session_id: "s1",
    message_type: "system",
    display_content: "done",
    ...partial,
  };
}

describe("isJobCallbackNotice", () => {
  it("matches injected completion notices", () => {
    expect(
      isJobCallbackNotice(msg({ data: { source: "job_callback", job_id: "j1" } })),
    ).toBe(true);
  });

  it("ignores ordinary system or tool rows", () => {
    expect(isJobCallbackNotice(msg({ data: {} }))).toBe(false);
    expect(
      isJobCallbackNotice(
        msg({ message_type: "tool_result", data: { job: { state: "completed" } } }),
      ),
    ).toBe(false);
  });

  it("still matches when display_content is empty", () => {
    expect(
      isJobCallbackNotice(
        msg({ display_content: "", data: { source: "job_callback", job_id: "j1" } }),
      ),
    ).toBe(true);
  });
});

describe("formLeftBlankByLaterCycle", () => {
  it("keeps a form that is still waiting for the user", () => {
    expect(formLeftBlankByLaterCycle([])).toBe(false);
  });

  it("drops a blank form once a job wake has started the next cycle", () => {
    expect(formLeftBlankByLaterCycle(["agent"])).toBe(true);
    expect(formLeftBlankByLaterCycle(["agent", "user"])).toBe(true);
  });

  it("leaves a real reply to the normal pairing path", () => {
    expect(formLeftBlankByLaterCycle(["user"])).toBe(false);
    expect(formLeftBlankByLaterCycle(["user", "agent"])).toBe(false);
  });
});
