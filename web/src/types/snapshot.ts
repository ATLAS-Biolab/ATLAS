import type { RouteLocationRaw } from "vue-router";
import type { ProjectUserLabel } from "@/types/project";

/** `users` 仅指定账号；`authenticated` 持链接且已登录；`link` 任何持链接者（免登录）。 */
export type SnapshotAudience = "users" | "link" | "authenticated";

export interface SnapshotSummary {
  id: string;
  title: string;
  audience: SnapshotAudience;
  message_count: number;
  created_at: string;
  revoked_at: string | null;
  creator: ProjectUserLabel;
  /** 创建者列表里的唯一分享路径，形如 ``/s/<token>``（与创建时一致；密钥轮换后可能为 null）。 */
  link_path?: string | null;
}

export interface SnapshotAttachment {
  resource_id: string;
  path?: string;
  name?: string;
  mime_type?: string;
  size?: number;
  kind?: "image" | "file";
  display_name?: string | null;
}

export interface SnapshotMention {
  kind: "workspace_path";
  id: string;
  label: string;
}

export interface SnapshotMessage {
  id: string;
  message_type: "user_input" | "assistant_response" | "tool_call";
  display_content: string;
  is_error: boolean;
  tool_name: string | null;
  created_at: string | null;
  data: {
    attachments?: SnapshotAttachment[];
    composer_mentions?: SnapshotMention[];
  };
}

/** 创建前的勾选预览：一条用户消息，或两条用户消息之间的回复；只有 ``selectable`` 的可勾选。 */
export interface SnapshotTurn {
  id: string;
  role: "user" | "agent";
  selectable: boolean;
  messages: SnapshotMessage[];
}

export interface SnapshotFile {
  id: string;
  name: string;
  mime_type: string;
  size_bytes: number;
  sha256: string;
}

export interface SnapshotDetail extends SnapshotSummary {
  is_creator: boolean;
  messages: SnapshotMessage[];
  files: SnapshotFile[];
  viewers?: ProjectUserLabel[];
}

export interface SnapshotCreated {
  snapshot: SnapshotSummary;
  path: string;
  token: string | null;
  link_path: string | null;
}

/** 按 id（创建者/指定账号）或 token（持链接者）打开同一份快照。 */
export type SnapshotRef = { kind: "id"; id: string } | { kind: "token"; token: string };

/** 未登录访问公开快照时的登录/注册入口（登录后回到当前快照）。 */
export interface SnapshotGuestLinks {
  login: RouteLocationRaw;
  register: RouteLocationRaw;
}
