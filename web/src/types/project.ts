export interface ProjectTeamDefaults {
  template_id?: string;
  goal_hint?: string;
  coordination?: Record<string, unknown>;
}

export interface ProjectItem {
  id: string;
  name: string;
  slug: string;
  owner_id: string;
  settings?: Record<string, unknown> & { team_defaults?: ProjectTeamDefaults };
  created_at: string;
  updated_at: string;
  /** 成员总数（列表接口返回） */
  member_count?: number;
  /** 最多 5 位成员，所有者在首位 */
  members_preview?: ProjectUserLabel[];
  /** 当前用户视角下最近活跃时间（排序依据，列表接口返回） */
  last_activity_at?: string;
  /** 当前用户该项目最近一次主任务成功完成时间（列表接口返回；无则为 null） */
  last_task_completed_at?: string | null;
  /** 当前用户该项目最近一次非空活跃主会话更新时间（列表接口返回；无则为 null） */
  last_session_updated_at?: string | null;
  /** 当前用户该项目下未读主会话数（列表接口返回） */
  unread_session_count?: number;
  /** 未读主会话提醒等级：存在失败/停止/中断时为 bad，否则为 done；无未读为 null */
  unread_tone?: "done" | "bad" | null;
}

export type ProjectListScope = "all" | "owned" | "joined";

export type ProjectRole = "owner" | "editor" | "viewer";

export interface ProjectUserLabel {
  user_id?: string;
  username?: string;
  nickname?: string;
  display_identifier?: string;
  avatar_url?: string | null;
}

export interface ProjectMemberItem extends ProjectUserLabel {
  user_id: string;
  role: ProjectRole;
  added_at: string;
  is_me: boolean;
}

export type ProjectInviteStatus = "active" | "expired";

/** 获得邀请链接的人：直接加入，或提交申请由所有者同意。 */
export type ProjectJoinMode = "direct" | "approval";

export type ProjectJoinRequestStatus = "pending" | "approved" | "rejected";

export interface ProjectInviteSettings {
  join_mode: ProjectJoinMode;
  /** 链接自复制起的有效天数。 */
  ttl_days: number;
}

export interface ProjectInviteLink extends ProjectInviteSettings {
  url: string;
  expires_at: string;
}

export interface ProjectJoinRequestItem {
  id: string;
  status: ProjectJoinRequestStatus;
  created_at: string;
  user: ProjectUserLabel;
}

export interface ProjectInvitePreview {
  project?: { id: string; name: string };
  owner?: ProjectUserLabel;
  status: ProjectInviteStatus;
  expires_at?: string;
  join_mode?: ProjectJoinMode;
  already_member?: boolean;
  request_status?: ProjectJoinRequestStatus | null;
}

export interface SharedFileItem {
  id: string;
  path: string;
  version: number;
  sha256: string;
  size_bytes: number;
  created_at: string;
  updated_at: string;
  owner: ProjectUserLabel;
  published_by: ProjectUserLabel;
}

export interface ProjectTaskItem {
  id: string;
  project_id: string;
  title: string;
  description: string;
  state: "pending" | "in_progress" | "done" | "blocked";
  created_by: string;
  assigned_agent_id: string | null;
  run_id: string | null;
  result: string;
  created_at: string;
  updated_at: string;
}
