import { hasMessage, t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

export const SESSION_AUTH_CODES = new Set([
  "invalid_session",
  "session_expired",
  "session_revoked",
  "account_disabled",
]);

export type SessionConflictKind =
  | "auth_revoked"
  | "session_expired"
  | "session_revoked"
  | "account_disabled"
  | "invalid_session";

const AUTH_EXEMPT = /\/api\/auth\/(login|register)(?:\?|$)/;

export function sessionConflictKind(reason: string | undefined | null): SessionConflictKind {
  const value = String(reason || "").trim();
  if (value === "logged_in_elsewhere" || value === "auth_revoked") return "auth_revoked";
  if (
    value === "session_expired" ||
    value === "session_revoked" ||
    value === "account_disabled" ||
    value === "invalid_session"
  ) {
    return value;
  }
  return "invalid_session";
}

export function parseSessionAuthFailure(detail: unknown): string | null {
  if (typeof detail === "string") {
    if (detail === "invalid session" || detail === "missing bearer token") {
      return "invalid_session";
    }
    return null;
  }
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === "string" && SESSION_AUTH_CODES.has(code)) return code;
  }
  return null;
}

export function handleAuthInvalid(reason?: string | null): void {
  const store = useAuthStore();
  if (store.revokeNotice || !store.authSessionId) return;
  const kind = sessionConflictKind(reason);
  const key = `sessionConflict.${kind}.body`;
  store.setRevokeNotice({
    reason: kind,
    message: hasMessage(key) ? t(key) : t("chat.session.authInvalid"),
  });
  store.clear();
}

function requestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.toString();
  return input.url;
}

export async function inspectAuthFailure(
  input: RequestInfo | URL,
  res: Response,
): Promise<void> {
  if (res.status !== 401) return;
  const url = requestUrl(input);
  if (AUTH_EXEMPT.test(url) || !url.includes("/api/")) return;
  let body: unknown = {};
  try {
    body = await res.clone().json();
  } catch {
    return;
  }
  const detail =
    body && typeof body === "object" && "detail" in body
      ? (body as { detail: unknown }).detail
      : body;
  const reason = parseSessionAuthFailure(detail);
  if (!reason) return;
  handleAuthInvalid(reason);
}

export function installAuthFetchInterceptor(): void {
  const original = globalThis.fetch.bind(globalThis);
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const res = await original(input, init);
    void inspectAuthFailure(input, res);
    return res;
  };
}

export function safeNextPath(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const path = raw.trim();
  if (!path.startsWith("/") || path.startsWith("//") || path.includes("://")) return null;
  if (path === "/" || path === "/login") return null;
  return path;
}
