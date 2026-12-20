import { apiFetch } from "@/api/client";
import { formatApiError } from "./useAuth";
import { t } from "@/i18n";

export async function accountAccessRequest(path: string, body?: Record<string, unknown>) {
  const res = await apiFetch("/api/auth/" + path, {
    method: body ? "POST" : "GET",
    ...(body ? { json: body } : {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(formatApiError(data.detail, t('common.error.save')));
  return data;
}
