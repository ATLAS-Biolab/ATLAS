import { ref } from "vue";
import { apiFetch, type HttpMethod } from "@/api/client";
import { t } from "@/i18n";
import { quotaExceededText } from "@/lib/storageQuota";
import type {
  ProjectInviteLink,
  ProjectInvitePreview,
  ProjectInviteSettings,
  ProjectJoinMode,
  ProjectJoinRequestItem,
  ProjectJoinRequestStatus,
  ProjectMemberItem,
  ProjectRole,
  SharedFileItem,
} from "@/types/project";

export interface SharedPublishAsset {
  source: string;
  target: string;
  rewrite_to: string;
}

export interface SharedPublishWarning {
  ref: string;
  reason: string;
}

export interface SharedPublishPreview {
  source: string;
  target: string;
  markdown: boolean;
  assets: SharedPublishAsset[];
  warnings: SharedPublishWarning[];
}

export interface WorkspaceCopyFile {
  source: string;
  path: string;
  size_bytes: number;
  created: boolean;
}

export interface WorkspaceCopyResult {
  source: string;
  target: string;
  is_dir: boolean;
  files: WorkspaceCopyFile[];
  assets: WorkspaceCopyFile[];
  created: number;
  warnings: SharedPublishWarning[];
}

export class ProjectApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string = "",
  ) {
    super(message);
  }
}

async function readError(res: Response, fallback: string): Promise<ProjectApiError> {
  const body = await res.json().catch(() => ({}));
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === "string") return new ProjectApiError(detail, res.status);
  if (detail && typeof detail === "object") {
    const { message, code } = detail as { message?: string; code?: string };
    const quotaText = quotaExceededText(detail);
    return new ProjectApiError(quotaText || message || fallback, res.status, code || "");
  }
  return new ProjectApiError(
    t("common.error.withStatus", { message: fallback, status: res.status }),
    res.status,
  );
}

async function request<T>(url: string, method: HttpMethod, fallback: string, body?: unknown): Promise<T> {
  const res = await apiFetch(url, {
    method,
    ...(body === undefined ? {} : { json: body }),
  });
  if (!res.ok) throw await readError(res, fallback);
  return (await res.json()) as T;
}

export interface DepartureImpact {
  session_count: number;
  owned_shared_files: number;
  owned_shared_bytes?: number;
  is_owner: boolean;
}

export interface DeletionImpact {
  member_count: number;
  session_count: number;
  shared_file_count: number;
}

/** 撤权已生效；``failed`` 表示物理清理稍后由服务端自动重试。 */
export interface CleanupStatus {
  id: string;
  kind: "member" | "project";
  status: "pending" | "done" | "failed";
}

/** 项目成员、邀请链接与共享区文件。 */
export function useProjectMembers() {
  const members = ref<ProjectMemberItem[]>([]);
  const myRole = ref<ProjectRole | null>(null);
  const inviteSettings = ref<ProjectInviteSettings | null>(null);
  const joinRequests = ref<ProjectJoinRequestItem[]>([]);
  const sharedFiles = ref<SharedFileItem[]>([]);
  /** 无元数据记录的存量共享文件归项目所有者。 */
  const projectOwnerId = ref<string | null>(null);
  let membersSeq = 0;
  let inviteSeq = 0;
  let requestsSeq = 0;

  function clearProjectState(): void {
    membersSeq += 1;
    inviteSeq += 1;
    requestsSeq += 1;
    members.value = [];
    myRole.value = null;
    inviteSettings.value = null;
    joinRequests.value = [];
  }

  async function loadMembers(projectId: string): Promise<void> {
    const seq = ++membersSeq;
    const data = await request<{ items: ProjectMemberItem[]; my_role: ProjectRole }>(
      `/api/projects/${projectId}/members`,
      "GET",
      t("projectMembers.loadFailed"),
    );
    if (seq !== membersSeq) return;
    members.value = data.items || [];
    myRole.value = data.my_role;
  }

  async function loadInviteSettings(projectId: string): Promise<void> {
    const seq = ++inviteSeq;
    const data = await request<Partial<ProjectInviteSettings>>(
      `/api/projects/${projectId}/invite-settings`,
      "GET",
      t("projectMembers.loadFailed"),
    );
    if (seq !== inviteSeq) return;
    inviteSettings.value = { join_mode: data.join_mode ?? "direct", ttl_days: data.ttl_days ?? 7 };
  }

  async function updateJoinMode(projectId: string, joinMode: ProjectJoinMode): Promise<void> {
    const seq = ++inviteSeq;
    const data = await request<ProjectInviteSettings>(
      `/api/projects/${projectId}/invite-settings`,
      "PUT",
      t("projectMembers.joinModeFailed"),
      { join_mode: joinMode },
    );
    if (seq === inviteSeq) inviteSettings.value = data;
  }

  /** 每次调用签发一条新链接，自此刻起有效 ``ttl_days`` 天，可多人使用。 */
  async function issueInviteLink(projectId: string): Promise<ProjectInviteLink> {
    const seq = ++inviteSeq;
    const data = await request<ProjectInviteSettings & { path: string; expires_at: string }>(
      `/api/projects/${projectId}/invites`,
      "POST",
      t("projectMembers.inviteFailed"),
    );
    if (seq === inviteSeq) {
      inviteSettings.value = { join_mode: data.join_mode, ttl_days: data.ttl_days };
    }
    return {
      url: `${window.location.origin}${data.path}`,
      expires_at: data.expires_at,
      join_mode: data.join_mode,
      ttl_days: data.ttl_days,
    };
  }

  /** 轮换邀请签名密钥，立即作废此前签发的全部邀请链接。 */
  async function resetInviteLink(projectId: string): Promise<ProjectInviteSettings> {
    const seq = ++inviteSeq;
    const data = await request<ProjectInviteSettings>(
      `/api/projects/${projectId}/invites/reset`,
      "POST",
      t("projectMembers.resetFailed"),
    );
    const next = { join_mode: data.join_mode, ttl_days: data.ttl_days };
    if (seq === inviteSeq) inviteSettings.value = next;
    return next;
  }

  async function loadJoinRequests(projectId: string): Promise<void> {
    const seq = ++requestsSeq;
    const data = await request<{ items?: ProjectJoinRequestItem[] }>(
      `/api/projects/${projectId}/join-requests`,
      "GET",
      t("projectMembers.loadFailed"),
    );
    if (seq !== requestsSeq) return;
    joinRequests.value = data.items || [];
  }

  async function decideJoinRequest(
    projectId: string,
    requestId: string,
    approve: boolean,
  ): Promise<void> {
    await request<unknown>(
      `/api/projects/${projectId}/join-requests/${encodeURIComponent(requestId)}/${approve ? "approve" : "reject"}`,
      "POST",
      t("projectMembers.decideFailed"),
    );
    joinRequests.value = joinRequests.value.filter((item) => item.id !== requestId);
    if (approve) await loadMembers(projectId);
  }

  async function previewInvite(token: string): Promise<ProjectInvitePreview> {
    return request<ProjectInvitePreview>(
      `/api/project-invites/${encodeURIComponent(token)}`,
      "GET",
      t("projectInvite.notFound"),
    );
  }

  /** 申请后加入模式下 ``requestStatus`` 为 ``pending``，此时尚未成为成员。 */
  async function acceptInvite(token: string): Promise<{
    projectId: string;
    joined: boolean;
    requestStatus: ProjectJoinRequestStatus | null;
  }> {
    const data = await request<{
      project: { id: string } | null;
      joined: boolean;
      request_status?: ProjectJoinRequestStatus | null;
    }>(
      `/api/project-invites/${encodeURIComponent(token)}/accept`,
      "POST",
      t("projectInvite.acceptFailed"),
    );
    return {
      projectId: data.project?.id || "",
      joined: data.joined,
      requestStatus: data.request_status ?? null,
    };
  }

  async function loadSharedFiles(projectId: string): Promise<void> {
    const data = await request<{ items: SharedFileItem[]; project_owner_id: string | null }>(
      `/api/projects/${projectId}/shared/files`,
      "GET",
      t("files.sharedLoadFailed"),
    );
    sharedFiles.value = data.items || [];
    projectOwnerId.value = data.project_owner_id;
  }

  async function previewSharedPublish(
    projectId: string,
    payload: { source: string; target?: string },
  ): Promise<SharedPublishPreview> {
    return request<SharedPublishPreview>(
      `/api/projects/${projectId}/shared/publish-preview`,
      "POST",
      t("files.publishPreviewFailed"),
      payload,
    );
  }

  async function publishShared(
    projectId: string,
    payload: {
      source: string;
      target?: string;
      overwrite?: boolean;
      expected_version?: number;
      include_assets?: boolean;
    },
  ): Promise<{ file: SharedFileItem; created: boolean; assets?: SharedFileItem[] }> {
    const data = await request<{
      file: SharedFileItem;
      created: boolean;
      assets?: SharedFileItem[];
    }>(
      `/api/projects/${projectId}/shared/publish`,
      "POST",
      t("files.publishFailed"),
      payload,
    );
    mergeSharedFiles([data.file, ...(data.assets || [])]);
    return data;
  }

  /** 整个目录逐文件发布到 ``/shared``；任一文件冲突则整体不发布。 */
  async function publishSharedFolder(
    projectId: string,
    payload: { source: string; target?: string; overwrite?: boolean; include_assets?: boolean },
  ): Promise<{ files: SharedFileItem[]; created: number }> {
    const data = await request<{ files: SharedFileItem[]; created: number }>(
      `/api/projects/${projectId}/shared/publish-folder`,
      "POST",
      t("files.publishFailed"),
      payload,
    );
    mergeSharedFiles(data.files);
    return data;
  }

  async function previewSharedCopy(
    projectId: string,
    payload: { source: string; target?: string },
  ): Promise<SharedPublishPreview> {
    return request<SharedPublishPreview>(
      `/api/projects/${projectId}/shared/copy-preview`,
      "POST",
      t("files.publishPreviewFailed"),
      payload,
    );
  }

  async function copySharedToWorkspace(
    projectId: string,
    payload: { source: string; target?: string; overwrite?: boolean; include_assets?: boolean },
  ): Promise<WorkspaceCopyResult> {
    return request<WorkspaceCopyResult>(
      `/api/projects/${projectId}/shared/copy-to-workspace`,
      "POST",
      t("files.copyFailed"),
      payload,
    );
  }

  function mergeSharedFiles(files: SharedFileItem[]): void {
    const replaced = new Set(files.map((item) => item.path));
    sharedFiles.value = [
      ...sharedFiles.value.filter((item) => !replaced.has(item.path)),
      ...files,
    ].sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  }

  async function deleteShared(projectId: string, path: string): Promise<void> {
    await request<unknown>(
      `/api/projects/${projectId}/shared/files?${new URLSearchParams({ path }).toString()}`,
      "DELETE",
      t("files.sharedDeleteFailed"),
    );
    sharedFiles.value = sharedFiles.value.filter((item) => item.path !== path);
  }

  async function departureImpact(projectId: string, userId: string): Promise<DepartureImpact> {
    return request<DepartureImpact>(
      `/api/projects/${projectId}/members/${encodeURIComponent(userId)}/departure-impact`,
      "GET",
      t("projectMembers.loadFailed"),
    );
  }

  async function leaveProject(projectId: string): Promise<CleanupStatus> {
    const data = await request<{ cleanup: CleanupStatus }>(
      `/api/projects/${projectId}/leave`,
      "POST",
      t("projectMembers.leaveFailed"),
      { confirm: true },
    );
    return data.cleanup;
  }

  async function removeMember(projectId: string, userId: string): Promise<CleanupStatus> {
    const data = await request<{ cleanup: CleanupStatus }>(
      `/api/projects/${projectId}/members/${encodeURIComponent(userId)}?confirm=true`,
      "DELETE",
      t("projectMembers.removeFailed"),
    );
    members.value = members.value.filter((item) => item.user_id !== userId);
    return data.cleanup;
  }

  async function transferOwnership(projectId: string, userId: string): Promise<void> {
    await request<unknown>(
      `/api/projects/${projectId}/transfer`,
      "POST",
      t("projectMembers.transferFailed"),
      { user_id: userId },
    );
    await loadMembers(projectId);
  }

  async function deletionImpact(projectId: string): Promise<DeletionImpact> {
    return request<DeletionImpact>(
      `/api/projects/${projectId}/deletion-impact`,
      "GET",
      t("common.error.load"),
    );
  }

  return {
    members,
    myRole,
    inviteSettings,
    joinRequests,
    sharedFiles,
    projectOwnerId,
    clearProjectState,
    loadMembers,
    loadInviteSettings,
    updateJoinMode,
    issueInviteLink,
    resetInviteLink,
    loadJoinRequests,
    decideJoinRequest,
    previewInvite,
    acceptInvite,
    loadSharedFiles,
    previewSharedPublish,
    publishShared,
    publishSharedFolder,
    previewSharedCopy,
    copySharedToWorkspace,
    deleteShared,
    departureImpact,
    leaveProject,
    removeMember,
    transferOwnership,
    deletionImpact,
  };
}
