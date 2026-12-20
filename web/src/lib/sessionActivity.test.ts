import { describe, expect, it } from "vitest";
import { endingIsSeen, listOutcome, presentTurnOutcome, rowActivity } from "@/lib/sessionActivity";

const base = {
  querying: false,
  pendingPermission: false,
  pendingUiKind: null as string | null,
  activity: "idle" as const,
  hasTranscript: true,
};

describe("presentTurnOutcome", () => {
  it("hides while the turn is streaming", () => {
    expect(presentTurnOutcome({ ...base, querying: true, activity: "done" })).toBeNull();
  });

  it("keeps a permission wait visible during the run", () => {
    expect(
      presentTurnOutcome({ ...base, querying: true, pendingPermission: true, activity: "running" }),
    ).toEqual({ tone: "wait", key: "needsAuth" });
  });

  it("uses the unanswered card ahead of a clean done", () => {
    expect(presentTurnOutcome({ ...base, pendingUiKind: "feedback.form", activity: "done" })).toEqual(
      { tone: "wait", key: "needsAnswer" },
    );
  });

  it("maps endings to red or blue and leaves them until the next send", () => {
    expect(presentTurnOutcome({ ...base, activity: "done" })).toEqual({ tone: "done", key: "done" });
    expect(presentTurnOutcome({ ...base, activity: "failed" })).toEqual({ tone: "bad", key: "failed" });
    expect(presentTurnOutcome({ ...base, activity: "interrupted" })).toEqual({
      tone: "bad",
      key: "interrupted",
    });
    expect(presentTurnOutcome({ ...base, activity: "cancelled" })).toEqual({
      tone: "bad",
      key: "cancelled",
    });
  });

  it("does not print 进行中 after Stop, while the run row is still winding down", () => {
    expect(presentTurnOutcome({ ...base, activity: "running" })).toBeNull();
    expect(presentTurnOutcome({ ...base, activity: "cancelled" })).toEqual({
      tone: "bad",
      key: "cancelled",
    });
  });

  it("gives other sessions a mark for the settled state only", () => {
    expect(listOutcome("done")).toEqual({ tone: "done", key: "done" });
    expect(listOutcome("needs_answer")).toEqual({ tone: "wait", key: "needsAnswer" });
    expect(listOutcome("cancelled")).toEqual({ tone: "bad", key: "cancelled" });
    expect(listOutcome("done", { seen: true })).toBeNull();
    expect(listOutcome("needs_answer", { seen: true })).toEqual({
      tone: "wait",
      key: "needsAnswer",
    });
    expect(listOutcome("running")).toBeNull();
    expect(listOutcome("idle")).toBeNull();
    expect(listOutcome(undefined)).toBeNull();
  });

  it("does not paint a newer done over an unanswered question", () => {
    expect(rowActivity("done", "r2", "needs_answer", "r2")).toBe("needs_answer");
    expect(rowActivity("done", "r2", "done", "r1")).toBeNull();
    expect(rowActivity("failed", "r2", "needs_answer", "r1")).toBe("failed");
    expect(rowActivity("done", "r1", "done", "r1")).toBe("done");
  });

  it("hides a listed ending only after that run was opened", () => {
    expect(endingIsSeen({ runId: "r1", listedRunId: "r1", listedUnseen: true })).toBe(false);
    expect(endingIsSeen({ runId: "r1", listedRunId: "r1", listedUnseen: false })).toBe(true);
    expect(endingIsSeen({ runId: "r2", listedRunId: "r1", listedUnseen: false })).toBe(false);
    expect(endingIsSeen({ runId: "r2", rememberedRunId: "r2" })).toBe(true);
    expect(endingIsSeen({ current: true, runId: "r2", listedUnseen: true })).toBe(true);
    expect(endingIsSeen({ current: true, pinnedUnread: true, runId: "r2", listedUnseen: true })).toBe(false);
    expect(listOutcome("idle", { pinnedUnread: true })).toEqual({ tone: "done", key: "done" });
    expect(listOutcome("idle", { seen: true, pinnedUnread: true })).toBeNull();
  });

  it("draws nothing on an empty transcript", () => {
    expect(presentTurnOutcome({ ...base, hasTranscript: false, activity: "done" })).toBeNull();
  });
});
