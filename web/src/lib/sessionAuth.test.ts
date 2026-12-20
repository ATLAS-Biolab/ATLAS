import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import "@/i18n";
import {
  handleAuthInvalid,
  parseSessionAuthFailure,
  safeNextPath,
  sessionConflictKind,
} from "@/lib/sessionAuth";
import { useAuthStore } from "@/stores/auth";

describe("sessionAuth", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
  });

  it("maps FastAPI session failures and ignores file access tokens", () => {
    expect(parseSessionAuthFailure("invalid session")).toBe("invalid_session");
    expect(parseSessionAuthFailure({ code: "session_expired", message: "expired" })).toBe(
      "session_expired",
    );
    expect(parseSessionAuthFailure("token expired")).toBeNull();
    expect(parseSessionAuthFailure("scope mismatch")).toBeNull();
  });

  it("clears the login store once and keeps a revoke notice", () => {
    const store = useAuthStore();
    store.setSession("session_abc123def4", "alice", "csrf", "user", "Alice", null, "user_1");
    handleAuthInvalid("session_expired");
    expect(store.authSessionId).toBeNull();
    expect(store.revokeNotice?.reason).toBe("session_expired");
    handleAuthInvalid("session_expired");
    expect(store.revokeNotice?.reason).toBe("session_expired");
    store.authSessionId = "session_abc123def4";
    handleAuthInvalid("session_revoked");
    expect(store.revokeNotice?.reason).toBe("session_expired");
  });

  it("only accepts internal next paths", () => {
    expect(safeNextPath("/projects")).toBe("/projects");
    expect(safeNextPath("/")).toBeNull();
    expect(safeNextPath("/login")).toBeNull();
    expect(safeNextPath("//evil")).toBeNull();
    expect(safeNextPath("https://evil.example")).toBeNull();
    expect(sessionConflictKind("logged_in_elsewhere")).toBe("auth_revoked");
  });
});
