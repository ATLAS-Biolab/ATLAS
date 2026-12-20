import { ref } from "vue";
import { apiFetch, extractErrorMessage, readResponseJson } from "@/api/client";
import { t } from "@/i18n";

export type NotificationCategory =
  | "maintenance"
  | "feature_update"
  | "bugfix"
  | "incident"
  | "announcement";

export type EmailDeliveryStatus = "pending" | "sending" | "sent" | "failed" | "skipped";

export interface EmailStats {
  total: number;
  pending: number;
  sending: number;
  sent: number;
  failed: number;
  skipped: number;
}

export interface AdminNotification {
  id: string;
  title: string;
  content: string;
  cover_image_url?: string | null;
  category: NotificationCategory;
  status: "published" | "archived" | string;
  expire_at?: string | null;
  audience_snapshot_count: number;
  read_count: number;
  send_email: boolean;
  email_stats: EmailStats;
  created_by: string;
  created_by_name: string;
  created_at: string;
  updated_at: string;
}

export interface AdminNotificationInput {
  title: string;
  content: string;
  category?: NotificationCategory;
  cover_image_url?: string | null;
  expire_at?: string | null;
  send_email?: boolean;
}

export interface AdminEmailDelivery {
  id: string;
  user_id: string;
  address: string;
  status: EmailDeliveryStatus;
  error?: string | null;
  retry_count: number;
  next_retry_at?: string | null;
  sent_at?: string | null;
  created_at: string;
}

export interface AdminEmailDeliveryPage {
  items: AdminEmailDelivery[];
  total: number;
  stats: EmailStats;
}

const BASE = "/api/auth/admin/notifications";

async function errorFrom(res: Response, fallback: string): Promise<Error> {
  if (res.status === 403) return new Error(t("common.error.adminRequired"));
  const body = await readResponseJson<{ detail?: unknown }>(res);
  const statusFallback = t("common.error.withStatus", { message: fallback, status: res.status });
  return new Error(extractErrorMessage(body?.detail, statusFallback));
}

export function useAdminNotifications() {
  const items = ref<AdminNotification[]>([]);
  const total = ref(0);
  const loading = ref(false);
  const error = ref("");
  let fetchSeq = 0;

  async function load(params: { status?: string; page: number; pageSize: number }) {
    const seq = ++fetchSeq;
    loading.value = true;
    error.value = "";
    try {
      const query = new URLSearchParams({
        page: String(params.page),
        page_size: String(params.pageSize),
      });
      if (params.status) query.set("status", params.status);
      const res = await apiFetch(`${BASE}?${query.toString()}`);
      if (seq !== fetchSeq) return;
      if (!res.ok) {
        const err = await errorFrom(res, t("common.error.load"));
        if (seq === fetchSeq) error.value = err.message;
        return;
      }
      const data = await readResponseJson<{ items?: AdminNotification[]; total?: number }>(res);
      if (seq !== fetchSeq) return;
      items.value = Array.isArray(data?.items) ? data.items : [];
      total.value = typeof data?.total === "number" ? data.total : items.value.length;
    } catch (exc) {
      if (seq === fetchSeq) {
        error.value = exc instanceof Error ? exc.message : t("common.error.load");
      }
    } finally {
      if (seq === fetchSeq) loading.value = false;
    }
  }

  async function create(input: AdminNotificationInput): Promise<void> {
    const res = await apiFetch(BASE, { method: "POST", json: input });
    if (!res.ok) throw await errorFrom(res, t("common.error.create"));
  }

  async function update(id: string, patch: Partial<AdminNotificationInput>): Promise<void> {
    const res = await apiFetch(`${BASE}/${encodeURIComponent(id)}`, {
      method: "PATCH",
      json: patch,
    });
    if (!res.ok) throw await errorFrom(res, t("common.error.update"));
  }

  async function archive(id: string): Promise<void> {
    const res = await apiFetch(`${BASE}/${encodeURIComponent(id)}/archive`, { method: "POST" });
    if (!res.ok) throw await errorFrom(res, t("common.error.update"));
  }

  async function remove(id: string): Promise<void> {
    const res = await apiFetch(`${BASE}/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw await errorFrom(res, t("common.error.delete"));
  }

  async function batchAction(action: "archive" | "delete", ids: string[]): Promise<number> {
    const res = await apiFetch(`${BASE}/batch`, {
      method: "POST",
      json: { action, ids },
    });
    if (!res.ok) throw await errorFrom(res, t("common.error.update"));
    const data = await readResponseJson<{ affected?: number }>(res);
    return typeof data?.affected === "number" ? data.affected : ids.length;
  }

  async function uploadImage(file: File): Promise<string> {
    const form = new FormData();
    form.append("file", file);
    const res = await apiFetch(`${BASE}/images`, { method: "POST", body: form });
    if (!res.ok) throw await errorFrom(res, t("common.error.upload"));
    const data = await readResponseJson<{ image_url?: string }>(res);
    if (!data?.image_url) throw new Error(t("common.error.upload"));
    return data.image_url;
  }

  async function loadEmails(
    id: string,
    params: { status?: string; page: number; pageSize: number },
  ): Promise<AdminEmailDeliveryPage> {
    const query = new URLSearchParams({
      page: String(params.page),
      page_size: String(params.pageSize),
    });
    if (params.status) query.set("status", params.status);
    const res = await apiFetch(`${BASE}/${encodeURIComponent(id)}/emails?${query.toString()}`);
    if (!res.ok) throw await errorFrom(res, t("common.error.load"));
    const data = await readResponseJson<Partial<AdminEmailDeliveryPage>>(res);
    return {
      items: Array.isArray(data?.items) ? data.items : [],
      total: typeof data?.total === "number" ? data.total : 0,
      stats: data?.stats ?? { total: 0, pending: 0, sending: 0, sent: 0, failed: 0, skipped: 0 },
    };
  }

  async function retryFailedEmails(id: string): Promise<number> {
    const res = await apiFetch(`${BASE}/${encodeURIComponent(id)}/emails/retry`, {
      method: "POST",
    });
    if (!res.ok) throw await errorFrom(res, t("common.error.update"));
    const data = await readResponseJson<{ retried?: number }>(res);
    return typeof data?.retried === "number" ? data.retried : 0;
  }

  return {
    items,
    total,
    loading,
    error,
    load,
    create,
    update,
    archive,
    remove,
    archiveMany: (ids: string[]) => batchAction("archive", ids),
    removeMany: (ids: string[]) => batchAction("delete", ids),
    uploadImage,
    loadEmails,
    retryFailedEmails,
  };
}
