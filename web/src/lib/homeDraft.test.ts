import { beforeEach, describe, expect, it } from "vitest";
import { stashHomeHandoff, takeHomeHandoff } from "./homeDraft";

beforeEach(() => {
  sessionStorage.clear();
});

describe("homeDraft", () => {
  it("hands off a trimmed draft with a new-session request exactly once", () => {
    stashHomeHandoff("  解释这个靶点  ");
    expect(takeHomeHandoff()).toBe("解释这个靶点");
    expect(takeHomeHandoff()).toBe("");
  });

  it("requests a new session without a draft", () => {
    stashHomeHandoff("   ");
    expect(takeHomeHandoff()).toBe("");
  });

  it("drops a stale draft when handing off without text", () => {
    stashHomeHandoff("旧草稿");
    stashHomeHandoff();
    expect(takeHomeHandoff()).toBe("");
  });
});
