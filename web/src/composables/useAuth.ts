import { apiFetch } from "@/api/client";
import { resetAdminConfigCache } from "@/composables/useAdminConfig";
import { hasMessage, locale, t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";

const API = "/api";

/**
 * 领域错误按 `{code, message, params}` 返回：优先查
 * `common.error.auth.<code>` 字典，未知 code 回落后端 message。
 */
function formatCodedError(detail: unknown): string | null {
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return null;
  const record = detail as { code?: unknown; message?: unknown; params?: unknown };
  if (typeof record.code !== "string") return null;
  const key = `common.error.auth.${record.code}`;
  const params = (record.params ?? {}) as Record<string, unknown>;
  if (hasMessage(key)) return t(key, params);
  return typeof record.message === "string" ? record.message : record.code;
}

function formatApiError(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  const coded = formatCodedError(detail);
  if (coded) return coded;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item) {
          const loc = "loc" in item && Array.isArray(item.loc) ? item.loc.join(".") : "";
          const msg = String((item as { msg: string }).msg);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return null;
      })
      .filter((msg): msg is string => Boolean(msg));
    if (messages.length) return messages.join("; ");
  }
  return fallback;
}

export { formatApiError };

export interface PublicConfig {
  email_configured: boolean;
  registration_mode: "open" | "invite_only" | "closed";
  bootstrap_available?: boolean;
}

/** 无鉴权公开配置（登录页/通知管理用）；失败返回 null，调用方按「未知」处理。 */
export async function fetchPublicConfig(): Promise<PublicConfig | null> {
  try {
    const res = await apiFetch(`${API}/auth/public-config`, {
      auth: false,
      headers: { "Accept-Language": locale.value },
    });
    if (!res.ok) return null;
    const body = await res.json().catch(() => ({}));
    return {
      email_configured: Boolean(body?.email_configured),
      registration_mode:
        body?.registration_mode === "open" || body?.registration_mode === "invite_only"
          ? body.registration_mode
          : "closed",
      bootstrap_available: Boolean(body?.bootstrap_available),
    };
  } catch {
    return null;
  }
}

export function authHeaders(method = "GET"): Record<string, string> {
  const store = useAuthStore();
  // Accept-Language 只影响 API 驱动的表单/目录文案，UI 文案走本地字典。
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "Accept-Language": locale.value,
  };
  if (store.authSessionId && store.authSessionId !== "cookie") {
    headers.Authorization = `Bearer ${store.authSessionId}`;
  }
  if (store.csrfToken && method !== "GET") {
    headers["X-CSRF-Token"] = store.csrfToken;
  }
  return headers;
}

export function useAuth() {
  const store = useAuthStore();

  async function login(username: string, password: string) {
    const res = await apiFetch(`${API}/auth/login`, {
      method: "POST",
      auth: false,
      headers: { "Content-Type": "application/json", "X-Atlas-Web": "1" },
      json: { identifier: username, password },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(formatApiError(body.detail, "login failed"));
    }
    const data = await res.json();
    return acceptLogin(data);
  }

  async function acceptLogin(data: any) {
    const previousUser = store.username;
    resetAdminConfigCache();
    if (previousUser && previousUser !== data.user.username) {
      useChatStore().clearChatId({ forgetStored: true });
    }
    store.setSession(
      data.auth_session_id,
      data.user.username,
      data.csrf_token,
      data.user.role ?? null,
      data.user.nickname ?? null,
      data.user.avatar_url ?? null,
      data.user.id ?? null,
    );
    return data;
  }

  async function register(input: {
    username?: string;
    password?: string;
    password_confirm?: string;
    email?: string;
    nickname?: string;
    signup_ticket?: string;
    invite_code?: string;
    organization?: string;
  }) {
    const res = await apiFetch(`${API}/auth/register`, {
      method: "POST",
      auth: false,
      headers: { "Content-Type": "application/json", "X-Atlas-Web": "1" },
      json: input,
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(formatApiError(body.detail, "register failed"));
    }
    const data = await res.json();
    return data.auth_session_id ? acceptLogin(data) : data;
  }

  async function requestEmailCode(input: { email: string; purpose: "signup" | "login" | "verify_email"; invite_code?: string }) {
    const res = await apiFetch(`${API}/auth/email-code/request`, {
      method: "POST", json: input,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(formatApiError(data.detail, t("portal.login.errorSendCode")));
    return data as { challenge_id: string; expires_in: number; retry_after: number };
  }

  async function verifyEmailCode(challenge_id: string, code: string) {
    const res = await apiFetch(`${API}/auth/email-code/verify`, {
      method: "POST", headers: { "X-Atlas-Web": "1" },
      json: { challenge_id, code },
    });
    const data = await res.json();
    if (!res.ok) throw new Error(formatApiError(data.detail, t("portal.login.errorLogin")));
    return data.auth_session_id ? acceptLogin(data) : data;
  }

  /** 忘记密码·发码：防枚举口径，200 即进入下一步；429=IP 限流。 */
  async function forgotPassword(email: string) {
    const res = await apiFetch(`${API}/auth/forgot-password`, {
      method: "POST",
      auth: false,
      headers: { "Content-Type": "application/json", "Accept-Language": locale.value },
      json: { email },
    });
    if (res.status === 429) throw new Error(t("portal.login.errorTooManyRequests"));
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(formatApiError(body.detail, t("portal.login.errorSendCode")));
    }
  }

  async function forgotPasswordConfirm(input: {
    email: string;
    code: string;
    new_password: string;
    password_confirm: string;
  }) {
    const res = await apiFetch(`${API}/auth/forgot-password/confirm`, {
      method: "POST",
      auth: false,
      headers: { "Content-Type": "application/json", "Accept-Language": locale.value },
      json: input,
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(formatApiError(body.detail, t("portal.login.errorReset")));
    }
  }

  /** 头像上传走 multipart：不能带 authHeaders 的 application/json，交给浏览器设 boundary。 */
  async function uploadAvatar(file: File): Promise<string> {
    const form = new FormData();
    form.append("file", file);
    const res = await apiFetch(`${API}/auth/avatar`, { method: "POST", body: form });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(formatApiError(body.detail, t("common.error.upload")));
    }
    const data = await res.json().catch(() => ({}));
    const url = String(data?.avatar_url || "");
    if (url) store.setAvatar(url);
    return url;
  }

  async function logout() {
    if (!store.authSessionId) return;
    try {
      await apiFetch(`${API}/auth/logout`, { method: "POST" });
    } finally {
      resetAdminConfigCache();
      useChatStore().clearChatId({ forgetStored: true });
      store.clear();
      store.clearRevokeNotice();
    }
  }

  return {
    login,
    register,
    requestEmailCode,
    verifyEmailCode,
    logout,
    forgotPassword,
    forgotPasswordConfirm,
    uploadAvatar,
    store,
  };


}

/** Restore a browser login from HttpOnly cookies; cached profile is not authentication. */
export async function resumeBrowserSession(): Promise<void> {
  const store = useAuthStore();
  const previousUser = store.username;
  const previousRole = store.role;
  try {
    const res = await apiFetch("/api/auth/me", { auth: false, credentials: "same-origin" });
    if (!res.ok) { resetAdminConfigCache(); store.clear(); return; }
    const { user, csrf_token } = await res.json();
    if ((previousUser && previousUser !== user.username) || (previousRole && previousRole !== user.role)) {
      resetAdminConfigCache();
    }
    store.setSession("cookie", user.username, csrf_token, user.role, user.nickname, user.avatar_url, user.id);
  } catch { resetAdminConfigCache(); store.clear(); }
}
