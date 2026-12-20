import { ref } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";

export interface SkillItem {
  skill_id: string;
  name: string;
  description: string;
  version: string;
  priority: number;
  forked_from: string | null;
  layer: "platform" | "user" | "community";
  tags: string[];
  /** Distinct users who forked this community listing. */
  copy_count?: number;
  star_count?: number;
  starred?: boolean;
  updated_at?: string;
  last_used_at?: string | null;
  publisher_username?: string;
  publisher_nickname?: string;
  is_publisher?: boolean;
  forked?: boolean;
  /** User-layer copy id when this platform/community skill has been forked. */
  user_fork_id?: string;
  /** Personal source skill_id linked to a published community skill (P2-2). */
  source_skill_id?: string | null;
  /** Present on community cards when this viewer has a pending or rejected publish request. */
  community_review?: {
    status: "submitted" | "rejected";
    admin_comment: string | null;
    request_id: string;
    listed: boolean;
  };
  /** Absent/true means enabled. Platform: effective enabled (global && user). User: owner paused. */
  enabled?: boolean;
  /** Platform global enabled status controlled by Admin. */
  global_enabled?: boolean;
  /** Current viewer's per-user enabled preference. */
  user_enabled?: boolean;
  /** Number of users directly enabling this community skill without forking. */
  enabled_user_count?: number;
  deleted?: boolean;
  is_system_template?: boolean;
  versions?: string[];
  upstream_version?: string | null;
  behind_upstream?: boolean;
}

export interface SkillCompanion {
  /** Path relative to the skill package root (e.g. scripts/run.py). */
  path: string;
  /** File size in bytes (when provided by the API). */
  size?: number;
  workspace_path?: string;
}

export interface AgentSkillBoundAgent {
  agent_id: string;
  name: string;
}

export interface AgentSkillItem {
  skill_id: string;
  name: string;
  description: string;
  version: string;
  tags: string[];
  layer: "agent";
  companions: string[];
  companion_count: number;
  bound_agents: AgentSkillBoundAgent[];
}

/** One `requires.resources[]` entry as reported by the skill detail API (5.7f). */
export interface SkillRequirement {
  kind: string;
  slug: string;
  optional: boolean;
  /** True when this deployment has an enabled resource of `kind` under `slug` visible to the viewer. */
  available: boolean;
  reason?: string;
  resource_id?: string;
  resource_name?: string;
}

export interface SkillDetail extends SkillItem {
  body: string;
  triggers: string[];
  /** Declared resource dependencies; absent on older servers. */
  requires?: SkillRequirement[];
  path: string;
  /** Byte size of SKILL.md on disk. */
  skill_md_size?: number;
  /** Non-SKILL.md files in the skill package (L3 companions). */
  companions?: SkillCompanion[];
  /** Number of whole-package archived revisions for a personal skill (Phase B). */
  revision_count?: number;
}

export interface SkillForkStatus {
  skill_id: string;
  forked_from_version: string | null;
  upstream_version: string | null;
  behind: boolean;
  diff: string;
}

export interface SkillVersionView {
  skill_id: string;
  version: string;
  current_version: string;
  is_current: boolean;
  content: string;
  body: string;
  name: string;
  description: string;
  diff_vs_current: string;
}

export interface SkillChangeRequest {
  request_id: string;
  skill_id: string;
  user_id: string;
  username?: string | null;
  nickname?: string | null;
  base_version: string;
  diff: string;
  reason: string;
  status: "draft" | "submitted" | "approved" | "rejected";
  review_comment: string | null;
  applied_version: string | null;
  created_at: string;
  updated_at: string;
}

export interface CommunitySecurityFinding {
  rule_id: string;
  severity: "critical" | "high" | "medium" | "low" | "info";
  confidence: "high" | "medium" | "low";
  file: string;
  line_start: number;
  line_end: number;
  evidence_redacted: string;
  remediation: string;
  execution_tier: "auto_run" | "on_invocation" | "on_demand" | "static_text";
}

export interface CommunitySecurityReport {
  package_digest: string;
  status: "complete" | "incomplete" | "failed";
  coverage_complete: boolean;
  policy_verdict: "ok" | "warn" | "blocker" | "unavailable";
  findings: CommunitySecurityFinding[];
  unanalyzed_files: Array<{
    path: string;
    size: number;
    sha256: string;
    reason: string;
  }>;
  summary: {
    files_total: number;
    files_analyzed: number;
    bytes_total: number;
    bytes_analyzed: number;
    finding_count: number;
  };
  failure_reason: string | null;
}

export interface PackageDiffResult {
  from_version: string;
  to_version: string;
  from_content: string;
  to_content: string;
  diff_text: string;
  companions_added: string[];
  companions_removed: string[];
  companions_modified: string[];
}

export interface PlatformSkillRevision {
  revision_id: string;
  skill_id: string;
  version: string;
  package_digest: string;
  source: string;
  actor_user_id: string | null;
  created_at: string;
}

export interface PlatformSkillRevisionDiff extends PackageDiffResult {
  revision: PlatformSkillRevision;
}

export interface CompanionTextDiff {
  path: string;
  diff_text: string;
  truncated: boolean;
}

export interface UserSkillRevision {
  revision_id: string;
  skill_id: string;
  version: string;
  package_digest: string;
  source: string;
  note: string;
  created_at: string;
  is_current: boolean;
}

export interface UserSkillRevisionDiff extends PackageDiffResult {
  revision: UserSkillRevision;
  companion_diffs: CompanionTextDiff[];
}

export interface UserSkillRollbackResult {
  skill: {
    skill_id: string;
    name: string;
    version: string;
    description: string;
  };
  revision_id: string | null;
  restored_from_revision_id: string;
  restored_from_version: string;
}

export interface AdminCommunityListing {
  skill_id: string;
  name: string;
  description: string;
  version: string;
  publisher_user_id: string;
  publisher_username: string;
  source_skill_id: string | null;
  status: "published" | "unpublished" | "taken_down";
  status_reason: string | null;
  taken_down_by: string | null;
  taken_down_at: string | null;
  enabled_user_count: number;
  copy_count: number;
  star_count: number;
  published_at: string;
  updated_at: string;
  files_present: boolean;
}

export interface CommunityPublishRequest {
  request_id: string;
  skill_id: string;
  source_skill_id?: string | null;
  user_id: string;
  username: string;
  nickname?: string | null;
  skill_name: string;
  skill_version: string;
  package_digest: string;
  status: "submitted" | "approved" | "rejected";
  verdict: "ok" | "warn" | "blocker" | "unavailable";
  review_in_progress?: boolean;
  report_md: string;
  review_model: string | null;
  admin_comment: string | null;
  reviewed_by: string | null;
  created_at: string;
  updated_at: string;
  reviewed_at: string | null;
  skill_content?: string;
  companions?: SkillCompanion[];
  manifest?: Array<{ path: string; size: number; sha256: string }>;
  security_report?: CommunitySecurityReport;
  scanner_versions?: Record<string, string>;
  policy_digest?: string;
  snapshot_error?: string;
  diff_vs_live?: PackageDiffResult | null;
}

export type CommunitySort = "copy_count" | "star_count" | "updated_at";

export type SkillEngagementScope = "community" | "platform";

interface SkillFetchOptions {
  includeDeleted?: boolean;
}

const API = "/api/resources/skills";
const COMMUNITY_API = "/api/resources/community/skills";
const COMMUNITY_REQUESTS_API = "/api/resources/community/publish-requests";
const ADMIN_COMMUNITY_API = "/api/admin/community-skills/requests";
const ADMIN_API = "/api/admin/skill-change-requests";
const ADMIN_SKILLS_API = "/api/admin/skills";
const ADMIN_AGENT_SKILLS_API = "/api/admin/agent-skills";

async function ensureOk(res: Response, fallback: string): Promise<void> {
  if (res.ok) return;
  const body = await res.json().catch(() => ({}));
  throw new Error(String(body.detail || fallback));
}

export function useSkills() {
  const items = ref<SkillItem[]>([]);
  const communityItems = ref<SkillItem[]>([]);
  const communityTotal = ref(0);
  const communityCatalogTotal = ref(0);
  const myPublishRequests = ref<CommunityPublishRequest[]>([]);
  const loading = ref(false);
  const error = ref("");
  let communityQuery: {
    q: string;
    sort: CommunitySort;
    limit: number;
    offset: number;
  } = {
    q: "",
    sort: "copy_count",
    limit: 100,
    offset: 0,
  };

  async function refresh(options?: SkillFetchOptions) {
    loading.value = true;
    error.value = "";
    try {
      const params = new URLSearchParams();
      if (options?.includeDeleted) params.set("include_deleted", "true");
      const suffix = params.size ? `?${params}` : "";
      const res = await apiFetch(`${API}${suffix}`);
      await ensureOk(res, t("common.error.loadSkills"));
      const data = (await res.json()) as { items?: SkillItem[] };
      items.value = Array.isArray(data.items) ? data.items : [];
    } catch (exc) {
      items.value = [];
      error.value = exc instanceof Error ? exc.message : t("common.error.loadSkills");
    } finally {
      loading.value = false;
    }
  }

  async function fetchDetail(
    skillId: string,
    layer?: string,
  ): Promise<SkillDetail> {
    const base = layer === "community" ? COMMUNITY_API : API;
    const params = new URLSearchParams();
    if (layer && layer !== "community") params.set("layer", layer);
    const suffix = params.size ? `?${params}` : "";
    const res = await apiFetch(`${base}/${encodeURIComponent(skillId)}${suffix}`);
    await ensureOk(res, t("common.error.loadSkills"));
    return (await res.json()) as SkillDetail;
  }

  async function fetchCompanionContent(
    skillId: string,
    path: string,
    layer?: string,
  ): Promise<{ skill_id: string; path: string; content: string }> {
    const params = new URLSearchParams({ path });
    if (layer === "community") {
      const res = await apiFetch(`${COMMUNITY_API}/${encodeURIComponent(skillId)}/companions/content?${params}`);
      await ensureOk(res, t("portal.skills.companionLoadFailed"));
      return (await res.json()) as { skill_id: string; path: string; content: string };
    }
    if (layer) params.set("layer", layer);
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/companions/content?${params}`);
    await ensureOk(res, t("portal.skills.companionLoadFailed"));
    return (await res.json()) as { skill_id: string; path: string; content: string };
  }

  async function install(content: string, overwrite = false): Promise<void> {
    const res = await apiFetch(`${API}/install`, {
      method: "POST",
      body: JSON.stringify({ content, overwrite }),
    });
    await ensureOk(res, t("common.error.install"));
    await refresh();
  }

  async function installFromFile(file: File, overwrite = false): Promise<void> {
    const form = new FormData();
    form.append("file", file);
    const res = await apiFetch(`${API}/install-file?overwrite=${overwrite}`, {
      method: "POST",
      body: form,
    });
    await ensureOk(res, t("common.error.install"));
    await refresh();
  }

  async function remove(skillId: string): Promise<void> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}`, {
      method: "DELETE",
    });
    await ensureOk(res, t("common.error.deleteSkill"));
    await refresh();
  }

  async function fork(
    skillId: string,
    options?: SkillFetchOptions,
  ): Promise<{ skill_id: string; name: string }> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/fork`, {
      method: "POST",
    });
    await ensureOk(res, t("common.error.forkSkill"));
    const data = (await res.json()) as { skill?: { skill_id?: string; name?: string } };
    await refresh(options);
    return {
      skill_id: data.skill?.skill_id || skillId,
      name: data.skill?.name || skillId,
    };
  }

  async function refreshCommunity(options?: {
    q?: string;
    sort?: CommunitySort;
    limit?: number;
    offset?: number;
  }): Promise<void> {
    try {
      if (options) communityQuery = { ...communityQuery, ...options };
      const params = new URLSearchParams({
        sort: communityQuery.sort,
        limit: String(communityQuery.limit),
        offset: String(communityQuery.offset),
      });
      if (communityQuery.q.trim()) params.set("q", communityQuery.q.trim());
      const res = await apiFetch(`${COMMUNITY_API}?${params}`);
      await ensureOk(res, t("common.error.loadSkills"));
      const data = (await res.json()) as { items?: SkillItem[]; total?: number };
      communityItems.value = (Array.isArray(data.items) ? data.items : []).map((item) => ({
        ...item,
        name: item.name || item.skill_id,
        description: item.description || "",
        tags: Array.isArray(item.tags) ? item.tags : [],
        version: item.version || "",
        layer: "community",
      }));
      communityTotal.value = Number(data.total ?? communityItems.value.length);
      if (!communityQuery.q.trim()) {
        communityCatalogTotal.value = communityTotal.value;
      }
    } catch {
      communityItems.value = [];
      communityTotal.value = 0;
      if (!communityQuery.q.trim()) {
        communityCatalogTotal.value = 0;
      }
    }
  }

  async function refreshCommunityCatalogTotal(): Promise<void> {
    if (!communityQuery.q.trim()) return;
    try {
      const res = await apiFetch(`${COMMUNITY_API}?limit=1&offset=0`);
      if (!res.ok) return;
      const data = (await res.json()) as { total?: number };
      communityCatalogTotal.value = Number(data.total ?? 0);
    } catch {
      // Keep previous total on transient error.
    }
  }

  async function setSkillStar(
    scope: SkillEngagementScope,
    skillId: string,
    starred: boolean,
  ): Promise<{ starred: boolean; star_count: number }> {
    const path =
      scope === "community"
        ? `${COMMUNITY_API}/${encodeURIComponent(skillId)}/star`
        : `/api/resources/platform/skills/${encodeURIComponent(skillId)}/star`;
    const res = await apiFetch(path, {
      method: starred ? "PUT" : "DELETE",
    });
    await ensureOk(res, t("portal.skills.communityStarFailed"));
    const data = (await res.json()) as { starred: boolean; star_count: number };
    const apply = (entry: SkillItem | undefined) => {
      if (!entry) return;
      entry.starred = data.starred;
      entry.star_count = data.star_count;
    };
    apply(communityItems.value.find((entry) => entry.skill_id === skillId));
    apply(
      items.value.find(
        (entry) =>
          entry.skill_id === skillId &&
          entry.layer === (scope === "community" ? "community" : "platform"),
      ),
    );
    return data;
  }

  async function refreshMyPublishRequests(): Promise<void> {
    try {
      const res = await apiFetch(COMMUNITY_REQUESTS_API);
      if (!res.ok) {
        myPublishRequests.value = [];
        return;
      }
      const data = (await res.json()) as { items?: CommunityPublishRequest[] };
      myPublishRequests.value = Array.isArray(data.items) ? data.items : [];
    } catch {
      myPublishRequests.value = [];
    }
  }

  async function publishToCommunity(skillId: string): Promise<CommunityPublishRequest> {
    const res = await apiFetch(`${COMMUNITY_API}/${encodeURIComponent(skillId)}/publish`, {
      method: "POST",
    });
    await ensureOk(res, t("portal.skills.publishFailed"));
    const data = (await res.json()) as { request: CommunityPublishRequest };
    await Promise.all([
      refresh(),
      refreshCommunity(),
      refreshCommunityCatalogTotal(),
      refreshMyPublishRequests(),
    ]);
    return data.request;
  }

  async function unpublishFromCommunity(skillId: string): Promise<void> {
    const res = await apiFetch(`${COMMUNITY_API}/${encodeURIComponent(skillId)}`, {
      method: "DELETE",
    });
    await ensureOk(res, t("portal.skills.unpublishFailed"));
    await Promise.all([
      refreshCommunity(),
      refreshCommunityCatalogTotal(),
      refreshMyPublishRequests(),
    ]);
  }

  async function forkCommunity(
    skillId: string,
    options?: SkillFetchOptions,
  ): Promise<{ skill_id: string; name: string }> {
    const res = await apiFetch(`${COMMUNITY_API}/${encodeURIComponent(skillId)}/fork`, {
      method: "POST",
    });
    await ensureOk(res, t("common.error.forkSkill"));
    const data = (await res.json()) as { skill?: { skill_id?: string; name?: string } };
    await Promise.all([refresh(options), refreshCommunity()]);
    return {
      skill_id: data.skill?.skill_id || skillId,
      name: data.skill?.name || skillId,
    };
  }

  async function fetchForkStatus(skillId: string): Promise<SkillForkStatus> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/fork_status`);
    await ensureOk(res, t("common.error.loadForkStatus"));
    return (await res.json()) as SkillForkStatus;
  }

  async function fetchVersion(
    skillId: string,
    version: string,
  ): Promise<SkillVersionView> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/versions/${encodeURIComponent(version)}`);
    await ensureOk(res, t("common.error.loadSkillVersion"));
    return (await res.json()) as SkillVersionView;
  }

  // —— 平台变更请求（PR 式回馈）——

  async function submitChangeRequest(skillId: string, reason: string): Promise<void> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/change-requests`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    });
    await ensureOk(res, t("common.error.submitChangeRequest"));
  }

  async function fetchMyChangeRequests(): Promise<SkillChangeRequest[]> {
    const res = await apiFetch(`${API}/change-requests`);
    await ensureOk(res, t("common.error.loadChangeRequests"));
    const data = (await res.json()) as { items?: SkillChangeRequest[] };
    return Array.isArray(data.items) ? data.items : [];
  }

  async function fetchAdminChangeRequests(status?: string): Promise<SkillChangeRequest[]> {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    const res = await apiFetch(`${ADMIN_API}${qs}`);
    await ensureOk(res, t("common.error.loadAdminChangeRequests"));
    const data = (await res.json()) as { items?: SkillChangeRequest[] };
    return Array.isArray(data.items) ? data.items : [];
  }

  async function fetchMyChangeRequestDetail(
    requestId: string,
  ): Promise<{ request: SkillChangeRequest & { proposed_content?: string }; base_content: string }> {
    const res = await apiFetch(`${API}/change-requests/${encodeURIComponent(requestId)}`);
    await ensureOk(res, t("common.error.loadChangeRequests"));
    const data = (await res.json()) as {
      request?: SkillChangeRequest & { proposed_content?: string };
      base_content?: string;
    };
    if (!data.request) throw new Error(t("common.error.loadChangeRequests"));
    return { request: data.request, base_content: data.base_content ?? "" };
  }

  async function fetchAdminChangeRequestDetail(requestId: string): Promise<SkillChangeRequest & { proposed_content?: string }> {
    const res = await apiFetch(`${ADMIN_API}/${encodeURIComponent(requestId)}`);
    await ensureOk(res, t("common.error.loadAdminChangeRequests"));
    const data = (await res.json()) as { request?: SkillChangeRequest & { proposed_content?: string } };
    if (!data.request) throw new Error(t("common.error.loadAdminChangeRequests"));
    return data.request;
  }

  async function reviewChangeRequest(
    requestId: string,
    decision: "approve" | "reject",
    comment = "",
  ): Promise<void> {
    const res = await apiFetch(`${ADMIN_API}/${encodeURIComponent(requestId)}/${decision}`, {
      method: "POST",
      body: JSON.stringify({ comment }),
    });
    await ensureOk(res, t("common.error.reviewChangeRequest"));
  }

  async function fetchAdminCommunityRequests(status?: string): Promise<CommunityPublishRequest[]> {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    const res = await apiFetch(`${ADMIN_COMMUNITY_API}${qs}`);
    await ensureOk(res, t("admin.skills.reviewFailed"));
    const data = (await res.json()) as { items?: CommunityPublishRequest[] };
    return Array.isArray(data.items) ? data.items : [];
  }

  async function fetchAdminCommunityRequestDetail(
    requestId: string,
  ): Promise<CommunityPublishRequest> {
    const res = await apiFetch(`${ADMIN_COMMUNITY_API}/${encodeURIComponent(requestId)}`);
    await ensureOk(res, t("admin.skills.reviewFailed"));
    const data = (await res.json()) as { request?: CommunityPublishRequest };
    if (!data.request) throw new Error(t("admin.skills.reviewFailed"));
    return data.request;
  }

  async function fetchAdminCommunityCompanionContent(
    requestId: string,
    path: string,
  ): Promise<{ path: string; content: string }> {
    const params = new URLSearchParams({ path });
    const res = await apiFetch(`${ADMIN_COMMUNITY_API}/${encodeURIComponent(requestId)}/companions/content?${params}`);
    await ensureOk(res, t("portal.skills.companionLoadFailed"));
    return (await res.json()) as { path: string; content: string };
  }

  async function reviewCommunityPublish(
    requestId: string,
    decision: "approve" | "reject",
    comment = "",
  ): Promise<void> {
    const res = await apiFetch(`${ADMIN_COMMUNITY_API}/${encodeURIComponent(requestId)}/${decision}`, {
      method: "POST",
      body: JSON.stringify({ comment }),
    });
    await ensureOk(res, t("admin.skills.reviewFailed"));
  }

  async function setPlatformEnabled(skillId: string, enabled: boolean): Promise<void> {
    const res = await apiFetch(`${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
    await ensureOk(res, t("portal.skills.toggleFailed"));
    const target = items.value.find((s) => s.skill_id === skillId && s.layer === "platform");
    if (target) {
      target.global_enabled = enabled;
      target.enabled = enabled && target.user_enabled !== false;
    }
  }

  async function setUserEnabled(
    skillId: string,
    enabled: boolean,
    layer: "user" | "platform" | "community" = "user",
  ): Promise<void> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/enabled`, {
      method: "PATCH",
      body: JSON.stringify({ enabled, layer }),
    });
    await ensureOk(res, t("portal.skills.toggleFailed"));
    const target = items.value.find((s) => s.skill_id === skillId && s.layer === layer);
    if (target) {
      if (layer === "platform") {
        target.user_enabled = enabled;
        target.enabled = enabled && target.global_enabled !== false;
      } else {
        target.user_enabled = enabled;
        target.enabled = enabled;
      }
    }
  }

  async function setCommunitySkillEnabled(
    skillId: string,
    enabled: boolean,
  ): Promise<{ enabled: boolean; enabled_user_count: number }> {
    const res = await apiFetch(`${COMMUNITY_API}/${encodeURIComponent(skillId)}/enabled`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
    await ensureOk(res, t("portal.skills.toggleFailed"));
    const data = (await res.json()) as { enabled?: boolean; enabled_user_count?: number };
    const nextEnabled = Boolean(data.enabled);
    const nextCount = Number(data.enabled_user_count ?? 0);
    const card = communityItems.value.find((s) => s.skill_id === skillId);
    if (card) {
      card.enabled = nextEnabled;
      card.user_enabled = nextEnabled;
      card.enabled_user_count = nextCount;
    }
    return { enabled: nextEnabled, enabled_user_count: nextCount };
  }

  async function postSkillZipForm(
    url: string,
    file: File,
    errFallback: string,
  ): Promise<Response> {
    const form = new FormData();
    form.append("file", file);
    const res = await apiFetch(url, {
      method: "POST",
      body: form,
    });
    await ensureOk(res, errFallback);
    return res;
  }

  async function downloadSkillZip(
    url: string,
    fallbackName: string,
    errFallback: string,
  ): Promise<void> {
    const res = await apiFetch(url);
    await ensureOk(res, errFallback);
    const blob = await res.blob();
    const disposition = res.headers.get("Content-Disposition") || "";
    const match = /filename="?([^"]+)"?/i.exec(disposition);
    const filename = match?.[1] || fallbackName;
    const blobUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(blobUrl);
  }

  async function uploadPlatformSkill(
    file: File,
    overwrite = false,
  ): Promise<{ unchanged: boolean; version: string; revision_id: string | null }> {
    const qs = overwrite ? "?overwrite=true" : "";
    const res = await postSkillZipForm(
      `${ADMIN_SKILLS_API}/upload${qs}`,
      file,
      t("portal.skills.platformUploadFailed"),
    );
    const data = (await res.json()) as {
      unchanged?: boolean;
      revision_id?: string | null;
      skill?: { version?: string };
    };
    return {
      unchanged: Boolean(data.unchanged),
      version: data.skill?.version ?? "",
      revision_id: data.revision_id ?? null,
    };
  }

  async function overwritePlatformSkillPackage(
    skillId: string,
    file: File,
  ): Promise<{ unchanged: boolean; version: string; revision_id: string | null }> {
    const res = await postSkillZipForm(
      `${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/upload`,
      file,
      t("portal.skills.platformUploadFailed"),
    );
    const data = (await res.json()) as {
      unchanged?: boolean;
      revision_id?: string | null;
      skill?: { version?: string };
    };
    return {
      unchanged: Boolean(data.unchanged),
      version: data.skill?.version ?? "",
      revision_id: data.revision_id ?? null,
    };
  }

  async function fetchPlatformSkillRevisions(
    skillId: string,
  ): Promise<{ current_version: string | null; items: PlatformSkillRevision[] }> {
    const res = await apiFetch(`${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/revisions`);
    await ensureOk(res, t("admin.skills.revisionsLoadFailed"));
    const data = (await res.json()) as {
      current_version?: string | null;
      items?: PlatformSkillRevision[];
    };
    return {
      current_version: data.current_version ?? null,
      items: Array.isArray(data.items) ? data.items : [],
    };
  }

  async function fetchPlatformSkillRevisionDiff(
    skillId: string,
    revisionId: string,
  ): Promise<PlatformSkillRevisionDiff> {
    const res = await apiFetch(`${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/revisions/${encodeURIComponent(revisionId)}/diff`);
    await ensureOk(res, t("admin.skills.revisionsLoadFailed"));
    return (await res.json()) as PlatformSkillRevisionDiff;
  }

  async function rollbackPlatformSkillRevision(
    skillId: string,
    revisionId: string,
  ): Promise<{ version: string; revision_id: string | null }> {
    const res = await apiFetch(
      `${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/revisions/${encodeURIComponent(revisionId)}/rollback`,
      {
        method: "POST",
      },
    );
    await ensureOk(res, t("admin.skills.rollbackFailed"));
    const data = (await res.json()) as {
      skill?: { version?: string };
      revision_id?: string | null;
    };
    return {
      version: data.skill?.version ?? "",
      revision_id: data.revision_id ?? null,
    };
  }

  async function rerunAdminCommunityReview(requestId: string): Promise<CommunityPublishRequest> {
    const res = await apiFetch(
      `${ADMIN_COMMUNITY_API}/${encodeURIComponent(requestId)}/rerun-review`,
      {
        method: "POST",
      },
    );
    await ensureOk(res, t("admin.skills.rerunReviewFailed"));
    const data = (await res.json()) as { request: CommunityPublishRequest };
    return data.request;
  }

  async function fetchAdminCommunityListings(params?: {
    status?: string;
    q?: string;
    sort?: string;
    limit?: number;
    offset?: number;
  }): Promise<{ items: AdminCommunityListing[]; total: number }> {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.q) qs.set("q", params.q);
    if (params?.sort) qs.set("sort", params.sort);
    if (params?.limit != null) qs.set("limit", String(params.limit));
    if (params?.offset != null) qs.set("offset", String(params.offset));
    const query = qs.toString() ? `?${qs.toString()}` : "";
    const res = await apiFetch(`/api/admin/community-skills/listings${query}`);
    await ensureOk(res, t("admin.skills.communityLoadFailed"));
    const data = (await res.json()) as { items?: AdminCommunityListing[]; total?: number };
    return {
      items: Array.isArray(data.items) ? data.items : [],
      total: Number(data.total ?? 0),
    };
  }

  async function takedownAdminCommunitySkill(
    skillId: string,
    reason: string,
    purgeFiles = false,
  ): Promise<AdminCommunityListing> {
    const res = await apiFetch(
      `/api/admin/community-skills/${encodeURIComponent(skillId)}/takedown`,
      {
        method: "POST",
        body: JSON.stringify({ reason, purge_files: purgeFiles }),
      },
    );
    await ensureOk(res, t("admin.skills.takedownFailed"));
    const data = (await res.json()) as { listing: AdminCommunityListing };
    return data.listing;
  }

  async function restoreAdminCommunitySkill(skillId: string): Promise<AdminCommunityListing> {
    const res = await apiFetch(
      `/api/admin/community-skills/${encodeURIComponent(skillId)}/restore`,
      {
        method: "POST",
      },
    );
    await ensureOk(res, t("admin.skills.restoreCommunityFailed"));
    const data = (await res.json()) as { listing: AdminCommunityListing };
    return data.listing;
  }

  async function promoteAdminCommunitySkill(
    skillId: string,
    name?: string,
  ): Promise<{ skill_id: string; name: string; promoted_from: string }> {
    const res = await apiFetch(
      `/api/admin/community-skills/${encodeURIComponent(skillId)}/promote`,
      {
        method: "POST",
        body: JSON.stringify(name ? { name } : {}),
      },
    );
    await ensureOk(res, t("admin.skills.promoteFailed"));
    const data = (await res.json()) as {
      skill: { skill_id: string; name: string };
      promoted_from: string;
    };
    return {
      skill_id: data.skill.skill_id,
      name: data.skill.name,
      promoted_from: data.promoted_from,
    };
  }

  async function downloadPlatformPackage(skillId: string): Promise<void> {
    await downloadSkillZip(
      `${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/package`,
      `${skillId}.zip`,
      t("portal.skills.packageNotFound"),
    );
  }

  async function deletePlatformSkill(
    skillId: string,
    confirmId: string,
    options?: SkillFetchOptions,
  ): Promise<{ is_system_template: boolean }> {
    const res = await apiFetch(`${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}`, {
      method: "DELETE",
      body: JSON.stringify({ confirm_id: confirmId }),
    });
    await ensureOk(res, t("portal.skills.deleteFailed"));
    const data = (await res.json()) as { is_system_template?: boolean };
    await refresh(options);
    return { is_system_template: Boolean(data.is_system_template) };
  }

  async function fetchUserSkillRevisions(
    skillId: string,
  ): Promise<{
    current_version: string | null;
    current_digest: string | null;
    items: UserSkillRevision[];
  }> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/revisions`);
    await ensureOk(res, t("portal.skills.revisionsLoadFailed"));
    const data = (await res.json()) as {
      current_version?: string | null;
      current_digest?: string | null;
      items?: UserSkillRevision[];
    };
    return {
      current_version: data.current_version ?? null,
      current_digest: data.current_digest ?? null,
      items: Array.isArray(data.items) ? data.items : [],
    };
  }

  async function fetchUserSkillRevisionDiff(
    skillId: string,
    revisionId: string,
  ): Promise<UserSkillRevisionDiff> {
    const res = await apiFetch(`${API}/${encodeURIComponent(skillId)}/revisions/${encodeURIComponent(revisionId)}/diff`);
    await ensureOk(res, t("portal.skills.revisionsLoadFailed"));
    const data = (await res.json()) as UserSkillRevisionDiff;
    return {
      ...data,
      companions_added: Array.isArray(data.companions_added) ? data.companions_added : [],
      companions_removed: Array.isArray(data.companions_removed) ? data.companions_removed : [],
      companions_modified: Array.isArray(data.companions_modified) ? data.companions_modified : [],
      companion_diffs: Array.isArray(data.companion_diffs) ? data.companion_diffs : [],
    };
  }

  async function rollbackUserSkillRevision(
    skillId: string,
    revisionId: string,
  ): Promise<UserSkillRollbackResult> {
    const res = await apiFetch(
      `${API}/${encodeURIComponent(skillId)}/revisions/${encodeURIComponent(revisionId)}/rollback`,
      {
        method: "POST",
      },
    );
    await ensureOk(res, t("portal.skills.rollbackFailed"));
    return (await res.json()) as UserSkillRollbackResult;
  }

  async function resetSystemTemplateSkill(
    skillId: string,
    options?: SkillFetchOptions,
  ): Promise<void> {
    const res = await apiFetch(
      `${ADMIN_SKILLS_API}/${encodeURIComponent(skillId)}/reset-template`,
      {
        method: "POST",
      },
    );
    await ensureOk(res, t("admin.skills.resetTemplateFailed"));
    await refresh(options ?? { includeDeleted: true });
  }

  async function fetchAdminAgentSkills(): Promise<AgentSkillItem[]> {
    const res = await apiFetch(ADMIN_AGENT_SKILLS_API);
    await ensureOk(res, t("admin.skills.agentLoadFailed"));
    const data = (await res.json()) as { items?: AgentSkillItem[] };
    return Array.isArray(data.items) ? data.items : [];
  }

  async function uploadAdminAgentSkill(
    file: File,
    options?: { overwrite?: boolean },
  ): Promise<{ skill: AgentSkillItem; created: boolean }> {
    const qs = options?.overwrite ? "?overwrite=true" : "";
    const res = await postSkillZipForm(
      `${ADMIN_AGENT_SKILLS_API}/upload${qs}`,
      file,
      t("admin.skills.agentUploadFailed"),
    );
    return (await res.json()) as { skill: AgentSkillItem; created: boolean };
  }

  async function overwriteAdminAgentSkill(
    skillId: string,
    file: File,
  ): Promise<{ skill: AgentSkillItem; created: boolean }> {
    const res = await postSkillZipForm(
      `${ADMIN_AGENT_SKILLS_API}/${encodeURIComponent(skillId)}/upload`,
      file,
      t("admin.skills.agentUploadFailed"),
    );
    return (await res.json()) as { skill: AgentSkillItem; created: boolean };
  }

  async function downloadAdminAgentSkillPackage(skillId: string): Promise<void> {
    await downloadSkillZip(
      `${ADMIN_AGENT_SKILLS_API}/${encodeURIComponent(skillId)}/package`,
      `${skillId}.zip`,
      t("admin.skills.downloadFailed"),
    );
  }

  async function deleteAdminAgentSkill(
    skillId: string,
    options?: { force?: boolean },
  ): Promise<void> {
    const params = new URLSearchParams();
    if (options?.force) params.set("force", "true");
    const suffix = params.size ? `?${params}` : "";
    const res = await apiFetch(`${ADMIN_AGENT_SKILLS_API}/${encodeURIComponent(skillId)}${suffix}`, {
      method: "DELETE",
    });
    await ensureOk(res, t("admin.skills.agentDeleteFailed"));
  }

  return {
    items,
    communityItems,
    communityTotal,
    communityCatalogTotal,
    myPublishRequests,
    loading,
    error,
    refresh,
    refreshCommunity,
    setSkillStar,
    fetchDetail,
    fetchCompanionContent,
    install,
    installFromFile,
    remove,
    fork,
    forkCommunity,
    publishToCommunity,
    unpublishFromCommunity,
    refreshMyPublishRequests,
    fetchAdminCommunityRequests,
    fetchAdminCommunityRequestDetail,
    fetchAdminCommunityCompanionContent,
    reviewCommunityPublish,
    fetchForkStatus,
    fetchVersion,
    fetchUserSkillRevisions,
    fetchUserSkillRevisionDiff,
    rollbackUserSkillRevision,
    submitChangeRequest,
    fetchMyChangeRequests,
    fetchMyChangeRequestDetail,
    fetchAdminChangeRequests,
    fetchAdminChangeRequestDetail,
    reviewChangeRequest,
    setPlatformEnabled,
    setUserEnabled,
    setCommunitySkillEnabled,
    uploadPlatformSkill,
    overwritePlatformSkillPackage,
    fetchPlatformSkillRevisions,
    fetchPlatformSkillRevisionDiff,
    rollbackPlatformSkillRevision,
    rerunAdminCommunityReview,
    fetchAdminCommunityListings,
    takedownAdminCommunitySkill,
    restoreAdminCommunitySkill,
    promoteAdminCommunitySkill,
    downloadPlatformPackage,
    deletePlatformSkill,
    resetSystemTemplateSkill,
    fetchAdminAgentSkills,
    uploadAdminAgentSkill,
    overwriteAdminAgentSkill,
    downloadAdminAgentSkillPackage,
    deleteAdminAgentSkill,
  };
}
