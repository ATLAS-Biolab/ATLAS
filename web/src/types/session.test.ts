import { describe, expect, it } from "vitest";
import {
  isArchivedLegacySession,
  sessionCanManage,
  sessionCanPrompt,
  workspaceComposerEnabled,
} from "@/types/session";

function session(partial: {
  id: string;
  project_id?: string | null;
  kind?: "chat" | "assistant";
  parent_session_id?: string | null;
}) {
  return {
    id: partial.id,
    user_id: "u",
    kind: partial.kind ?? "chat",
    project_id: partial.project_id ?? null,
    parent_session_id: partial.parent_session_id ?? null,
    title: partial.id,
    is_active: true,
    created_at: "",
    updated_at: "",
  };
}

describe("isArchivedLegacySession", () => {
  it("flags standalone legacy chats while excluding assistant and project chats", () => {
    expect(isArchivedLegacySession(undefined)).toBe(false);
    expect(isArchivedLegacySession(session({ id: "web_old" }))).toBe(true);
    expect(isArchivedLegacySession(session({ id: "web_asst", kind: "assistant" }))).toBe(false);
    expect(isArchivedLegacySession(session({ id: "web_proj", project_id: "proj_1" }))).toBe(false);
    expect(
      isArchivedLegacySession(session({ id: "rev_1234567890ab", parent_session_id: "web_old" })),
    ).toBe(false);
  });
});

describe("sessionCanPrompt", () => {
  it("allows assistant and project sessions, but locks archived legacy chats", () => {
    expect(sessionCanPrompt(undefined)).toBe(false);
    expect(sessionCanPrompt(session({ id: "web_old" }))).toBe(false);
    expect(sessionCanPrompt(session({ id: "web_asst", kind: "assistant" }))).toBe(true);
    expect(sessionCanPrompt(session({ id: "web_proj", project_id: "proj_1" }))).toBe(true);
  });
});

describe("workspaceComposerEnabled", () => {
  it("locks archived legacy chats while keeping the assistant thread writable", () => {
    expect(workspaceComposerEnabled(session({ id: "web_daily" }), null)).toBe(false);
    expect(workspaceComposerEnabled(session({ id: "web_asst", kind: "assistant" }), null)).toBe(
      true,
    );
  });

  it("keeps the owner's project session writable when the project is writable", () => {
    expect(
      workspaceComposerEnabled(session({ id: "web_proj", project_id: "proj_1" }), true),
    ).toBe(true);
  });

  it("hides the composer when a project is selected but not yet known writable", () => {
    expect(workspaceComposerEnabled(undefined, false)).toBe(false);
    expect(workspaceComposerEnabled(session({ id: "web_unknown", project_id: "proj_1" }), false)).toBe(
      false,
    );
  });
});

describe("sessionCanManage", () => {
  it("lets the owner manage listed sessions", () => {
    expect(sessionCanManage(undefined)).toBe(false);
    expect(sessionCanManage(session({ id: "web_own" }))).toBe(true);
  });
});
