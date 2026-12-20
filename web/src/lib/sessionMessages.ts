import { apiFetch } from "@/api/client";
import type { DisplayMessage } from "@/types/message";

export interface SessionMessagesPage {
  items: DisplayMessage[];
  total: number;
  has_more: boolean;
  oldest_index: number | null;
  first_user?: DisplayMessage | null;
  ok?: boolean;
}

export async function fetchSessionMessagesPage(
  sessionId: string,
  opts: { beforeIndex?: number | null; limit?: number; includeFirstUser?: boolean } = {},
): Promise<SessionMessagesPage> {
  const params = new URLSearchParams();
  if (opts.beforeIndex != null) params.set("before_index", String(opts.beforeIndex));
  if (opts.limit != null) params.set("limit", String(opts.limit));
  if (opts.includeFirstUser) params.set("include_first_user", "true");
  const qs = params.toString();
  const url = `/api/sessions/${encodeURIComponent(sessionId)}/messages${qs ? `?${qs}` : ""}`;
  const res = await apiFetch(url);
  if (!res.ok) {
    return { items: [], total: 0, has_more: false, oldest_index: null, ok: false };
  }
  const data = (await res.json()) as Partial<SessionMessagesPage>;
  return {
    items: Array.isArray(data.items) ? data.items : [],
    total: Number(data.total || 0),
    has_more: Boolean(data.has_more),
    oldest_index: data.oldest_index ?? null,
    first_user: data.first_user ?? null,
    ok: true,
  };
}

export async function fetchAllSessionMessages(
  sessionId: string,
  pageSize = 300,
): Promise<DisplayMessage[]> {
  const collected: DisplayMessage[] = [];
  let before: number | undefined;
  for (let page = 0; page < 20; page += 1) {
    const batch = await fetchSessionMessagesPage(sessionId, {
      beforeIndex: before,
      limit: pageSize,
    });
    collected.unshift(...batch.items);
    if (!batch.has_more || batch.oldest_index == null) break;
    before = batch.oldest_index;
  }
  return collected;
}

export async function fetchSessionMessage(
  sessionId: string,
  messageId: string,
): Promise<DisplayMessage | null> {
  const res = await apiFetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}`,
  );
  if (!res.ok) return null;
  return (await res.json()) as DisplayMessage;
}
