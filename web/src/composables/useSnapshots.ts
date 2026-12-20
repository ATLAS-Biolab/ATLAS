import { apiFetch, type HttpMethod } from "@/api/client";
import { t } from "@/i18n";
import { quotaExceededText } from "@/lib/storageQuota";
import { triggerBrowserDownload } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";
import type {
  SnapshotCreated,
  SnapshotDetail,
  SnapshotMessage,
  SnapshotRef,
  SnapshotSummary,
  SnapshotTurn,
} from "@/types/snapshot";
import type { DisplayMessage } from "@/types/message";

export class SnapshotApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string = "",
  ) {
    super(message);
  }
}

async function readError(res: Response, fallback: string): Promise<SnapshotApiError> {
  const body = await res.json().catch(() => ({}));
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string") return new SnapshotApiError(detail, res.status);
  if (detail && typeof detail === "object") {
    const { message, code } = detail as { message?: string; code?: string };
    const quotaText = quotaExceededText(detail);
    if (quotaText) return new SnapshotApiError(quotaText, res.status, code || "quota_exceeded");
    if (code === "public_snapshots_disabled") {
      return new SnapshotApiError(t("snapshots.publicDisabledHint"), res.status, code);
    }
    return new SnapshotApiError(message || fallback, res.status, code || "");
  }
  return new SnapshotApiError(
    t("common.error.withStatus", { message: fallback, status: res.status }),
    res.status,
  );
}

async function send(url: string, method: HttpMethod, fallback: string, body?: unknown): Promise<Response> {
  const res = await apiFetch(url, {
    method,
    ...(body === undefined ? {} : { json: body }),
  });
  if (!res.ok) throw await readError(res, fallback);
  return res;
}

/** 快照在 API 中的根路径；两种入口的子资源路径一致。 */
export function snapshotBase(ref: SnapshotRef): string {
  return ref.kind === "id"
    ? `/api/snapshots/${encodeURIComponent(ref.id)}`
    : `/api/snapshot-links/${encodeURIComponent(ref.token)}`;
}

export function snapshotPageUrl(path: string): string {
  return `${window.location.origin}${path}`;
}

/** 冻结消息 → ChatPanel 消息；快照页与创建前的勾选预览共用。 */
export function snapshotDisplayMessages(
  messages: SnapshotMessage[],
  sessionId: string,
): DisplayMessage[] {
  return messages.map((message, index) => {
    const data: Record<string, unknown> = {};
    if (message.data.attachments) data.attachments = message.data.attachments;
    if (message.data.composer_mentions?.length) {
      data.composer_mentions = message.data.composer_mentions;
    }
    return {
      id: message.id,
      session_id: sessionId,
      // 冻结的工具调用只剩工具名；映射成 tool_result 标记后，ChatPanel 才会按会话页的
      // 规则把工具前的过程叙述与最终回答分开（只读模式不展示过程）。
      message_type: message.message_type === "tool_call" ? "tool_result" : message.message_type,
      display_content: message.display_content,
      is_error: message.is_error,
      message_index: index,
      tool_name: message.tool_name,
      created_at: message.created_at ?? undefined,
      data,
    };
  });
}

export function useSnapshots() {
  /** 创建链接快照：``link`` 免登录公开，``authenticated`` 仅已登录账号。 */
  async function createSnapshot(input: {
    sessionId: string;
    files: string[];
    title?: string;
    /** 勾选的条 id（见 ``previewSnapshot``）；缺省为整段会话。 */
    turnIds?: string[];
    audience?: "link" | "authenticated";
  }): Promise<SnapshotCreated> {
    const res = await send("/api/snapshots", "POST", t("snapshots.createFailed"), {
      session_id: input.sessionId,
      audience: input.audience ?? "link",
      files: input.files,
      title: input.title || null,
      turn_ids: input.turnIds ?? null,
    });
    return (await res.json()) as SnapshotCreated;
  }

  async function previewSnapshotInfo(
    sessionId: string,
  ): Promise<{ turns: SnapshotTurn[]; allowPublicSnapshots: boolean }> {
    const res = await send(
      `/api/snapshots/preview?session_id=${encodeURIComponent(sessionId)}`,
      "GET",
      t("snapshots.loadFailed"),
    );
    const data = (await res.json()) as {
      turns: SnapshotTurn[];
      allow_public_snapshots?: boolean;
    };
    return {
      turns: data.turns,
      allowPublicSnapshots: data.allow_public_snapshots !== false,
    };
  }

  async function previewSnapshot(sessionId: string): Promise<SnapshotTurn[]> {
    return (await previewSnapshotInfo(sessionId)).turns;
  }

  /** 本人创建且未撤销的快照，新的在前。 */
  async function listMySnapshots(): Promise<SnapshotSummary[]> {
    const res = await send("/api/snapshots?scope=mine", "GET", t("snapshots.links.loadFailed"));
    const { items } = (await res.json()) as { items: SnapshotSummary[] };
    return items.filter((item) => !item.revoked_at);
  }

  /** 撤销即删除快照内容，链接随之失效。 */
  async function deleteSnapshot(id: string): Promise<void> {
    await send(`/api/snapshots/${encodeURIComponent(id)}`, "DELETE", t("snapshots.links.deleteFailed"));
  }

  async function loadSnapshot(ref: SnapshotRef): Promise<SnapshotDetail> {
    const res = await send(snapshotBase(ref), "GET", t("snapshots.loadFailed"));
    return (await res.json()) as SnapshotDetail;
  }

  /** 附件与产物统一经 fetch 读取（id 入口需带登录态），转成 blob URL 给 ``<img>`` / 预览 / 下载使用。 */
  async function resourceObjectUrl(
    ref: SnapshotRef,
    kind: "files" | "attachments",
    id: string,
  ): Promise<string> {
    const res = await send(
      `${snapshotBase(ref)}/${kind}/${encodeURIComponent(id)}`,
      "GET",
      t("snapshots.resourceFailed"),
    );
    return URL.createObjectURL(await res.blob());
  }

  /** 同一快照内每个资源只取一次；离开页面时 ``release`` 统一回收 blob URL。 */
  function resourceCache(ref: SnapshotRef) {
    const urls = new Map<string, Promise<string>>();

    function url(kind: "files" | "attachments", id: string): Promise<string> {
      const key = `${kind}:${id}`;
      let pending = urls.get(key);
      if (!pending) {
        pending = resourceObjectUrl(ref, kind, id);
        pending.catch(() => urls.delete(key));
        urls.set(key, pending);
      }
      return pending;
    }

    async function download(fileId: string, name: string): Promise<void> {
      const filename = name.split("/").pop() || name;
      const authToken = useAuthStore().authSessionId;
      const usesBearer = Boolean(authToken && authToken !== "cookie");
      if (ref.kind === "token" && !usesBearer) {
        // 链接入口直接由浏览器流式落盘（后端附带 attachment 与 cookie 鉴权），避免大文件经 res.blob() 占满内存。
        triggerBrowserDownload(
          `${snapshotBase(ref)}/files/${encodeURIComponent(fileId)}`,
          filename,
        );
        return;
      }
      triggerBrowserDownload(await url("files", fileId), filename);
    }

    function release(): void {
      const pending = [...urls.values()];
      urls.clear();
      for (const item of pending) {
        item.then((value) => URL.revokeObjectURL(value)).catch(() => undefined);
      }
    }

    return { url, download, release };
  }

  return {
    createSnapshot,
    previewSnapshot,
    previewSnapshotInfo,
    listMySnapshots,
    deleteSnapshot,
    loadSnapshot,
    resourceCache,
  };
}
