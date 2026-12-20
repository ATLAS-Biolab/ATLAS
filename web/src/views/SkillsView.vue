<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { t, tEnum } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import SkillInstallDialog from "@/components/SkillInstallDialog.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import { useToast } from "@/composables/useToast";
import {
  type CommunityPublishRequest,
  type CommunitySort,
  type SkillChangeRequest,
  type SkillForkStatus,
  type SkillItem,
  useSkills,
} from "@/composables/useSkills";
import { compareText } from "@/lib/formatNumber";
import { sortSkillCatalog, SKILL_CATALOG_SORTS } from "@/lib/skillCatalogSort";
import { adminUserName } from "@/lib/adminUserDisplay";
import { skillUpdatedCardLabel } from "@/lib/skillUpdatedAt";
import { useAuthStore } from "@/stores/auth";

const router = useRouter();

const {
  items,
  communityItems,
  communityTotal,
  communityCatalogTotal,
  myPublishRequests,
  loading,
  error,
  refresh,
  refreshCommunity,
  refreshMyPublishRequests,
  remove,
  fork,
  forkCommunity,
  publishToCommunity,
  unpublishFromCommunity,
  fetchForkStatus,
  submitChangeRequest,
  fetchMyChangeRequests,
  fetchMyChangeRequestDetail,
  fetchAdminChangeRequests,
  fetchAdminChangeRequestDetail,
  reviewChangeRequest,
  setUserEnabled,
  setCommunitySkillEnabled,
} = useSkills();

const auth = useAuthStore();

// 发布审核功能开关：后续设为 true 即可恢复全部功能
const enableReviewFeatures = ref(false);

const toast = useToast();
function flash(message: string, tone: "ok" | "err" | "info" = "ok") {
  if (tone === "err") toast.danger(message);
  else if (tone === "info") toast.info(message);
  else toast.success(message);
}
const busyId = ref<string | null>(null);
const openMenuId = ref<string | null>(null);
const diffStatus = ref<SkillForkStatus | null>(null);
const submitTarget = ref<SkillItem | null>(null);
const submitReason = ref("");
const myRequests = ref<SkillChangeRequest[]>([]);
const adminRequests = ref<SkillChangeRequest[]>([]);
const adminDiff = ref<(SkillChangeRequest & { proposed_content?: string }) | null>(null);
const adminLoadingDetail = ref(false);
type AdminStatusFilter = "all" | "submitted" | "approved" | "rejected";
const adminStatusFilter = ref<AdminStatusFilter>("all");
const myRequestDetail = ref<{
  request: SkillChangeRequest & { proposed_content?: string };
  base_content: string;
} | null>(null);
const myRequestLoading = ref(false);
const showInstallDialog = ref(false);
const deleteConfirmTarget = ref<SkillItem | null>(null);
const unpublishConfirmTarget = ref<SkillItem | null>(null);
const reviewStatusTarget = ref<SkillItem | null>(null);

type LayerFilter = "all" | "user" | "platform" | "community";
const layerFilter = ref<LayerFilter>("all");
const searchQuery = ref("");
const communitySort = ref<CommunitySort>("copy_count");
const communitySortOptions = computed(() => [
  { value: "copy_count", label: t("portal.skills.communitySortCopies") },
  { value: "star_count", label: t("portal.skills.communitySortStars") },
  { value: "updated_at", label: t("portal.skills.communitySortRecent") },
]);
function setCommunitySort(value: string) {
  if ((SKILL_CATALOG_SORTS as readonly string[]).includes(value)) {
    communitySort.value = value as CommunitySort;
  }
}
const communityOffset = ref(0);
const communityPageSize = 24;
const communityPage = computed(
  () => Math.floor(communityOffset.value / communityPageSize) + 1,
);
const communityPageCount = computed(() =>
  Math.max(1, Math.ceil(communityTotal.value / communityPageSize)),
);

const catalogItems = computed(() =>
  items.value.filter(
    (s) =>
      s.layer === "user" ||
      (s.layer === "platform" && !s.deleted && (s.global_enabled ?? s.enabled) !== false),
  ),
);

function sortByNameStable(list: SkillItem[]): SkillItem[] {
  return [...list].sort((a, b) => compareText(a.name || a.skill_id, b.name || b.skill_id));
}

const filteredCatalogItems = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  const list = q ? catalogItems.value.filter((s) => matchesSearch(s, q)) : catalogItems.value;
  return sortByNameStable(list);
});

function skillTags(skill: SkillItem): string[] {
  return Array.isArray(skill.tags) ? skill.tags : [];
}

function cardUpdatedLabel(skill: SkillItem): string {
  return skillUpdatedCardLabel(skill.updated_at);
}

function matchesSearch(skill: SkillItem, q: string): boolean {
  if (!q) return true;
  const name = (skill.name || skill.skill_id || "").toLowerCase();
  const id = (skill.skill_id || "").toLowerCase();
  const desc = (skill.description || "").toLowerCase();
  const publisher = (skill.publisher_nickname || "").toLowerCase();
  return (
    name.includes(q) ||
    id.includes(q) ||
    desc.includes(q) ||
    skillTags(skill).some((tag) => tag.toLowerCase().includes(q)) ||
    publisher.includes(q)
  );
}

const communityFiltered = computed(() => {
  try {
    const q = searchQuery.value.trim().toLowerCase();
    return sortSkillCatalog(
      communityItems.value.filter((s) => matchesSearch(s, q)),
      communitySort.value,
    );
  } catch {
    return [];
  }
});

function openPublishRequest(skillId: string): CommunityPublishRequest | undefined {
  const req = latestPublishRequest(skillId);
  if (req && (req.status === "submitted" || req.status === "rejected")) return req;
  return undefined;
}

function withCommunityReview(skill: SkillItem, listed: boolean): SkillItem {
  const req = openPublishRequest(skill.skill_id);
  if (!req) return { ...skill, community_review: undefined };
  return {
    ...skill,
    community_review: {
      status: req.status as "submitted" | "rejected",
      admin_comment: req.admin_comment,
      request_id: req.request_id,
      listed,
    },
  };
}

function ghostFromRequest(req: CommunityPublishRequest): SkillItem {
  const sourceId = req.source_skill_id || req.skill_id;
  const user = items.value.find((item) => item.layer === "user" && item.skill_id === sourceId);
  return {
    skill_id: req.skill_id,
    source_skill_id: req.source_skill_id ?? null,
    name: user?.name || req.skill_name || req.skill_id,
    description: user?.description || "",
    version: user?.version || req.skill_version || "",
    updated_at: user?.updated_at,
    priority: user?.priority ?? 0,
    forked_from: user?.forked_from ?? null,
    layer: "community",
    tags: user?.tags ?? [],
    copy_count: 0,
    is_publisher: true,
    publisher_nickname: auth.nickname || undefined,
    forked: false,
    community_review: {
      status: req.status as "submitted" | "rejected",
      admin_comment: req.admin_comment,
      request_id: req.request_id,
      listed: false,
    },
  };
}

const mineCommunityItems = computed(() => {
  const listed = communityFiltered.value
    .filter((item) => item.is_publisher)
    .map((item) => withCommunityReview(item, true));
  const listedIds = new Set(listed.map((item) => item.skill_id));
  const q = searchQuery.value.trim().toLowerCase();
  const seen = new Set<string>();
  const ghosts: SkillItem[] = [];
  for (const req of myPublishRequests.value) {
    if (req.status !== "submitted" && req.status !== "rejected") continue;
    if (listedIds.has(req.skill_id) || seen.has(req.skill_id)) continue;
    seen.add(req.skill_id);
    const ghost = ghostFromRequest(req);
    if (matchesSearch(ghost, q)) ghosts.push(ghost);
  }
  return sortSkillCatalog([...listed, ...ghosts], communitySort.value);
});

const othersCommunityItems = computed(() =>
  communityFiltered.value.filter((item) => !item.is_publisher),
);

/** 「全部」统一展示个人 → 平台 → 社区，底部来源图标区分归属。 */
const visibleSkills = computed<SkillItem[]>(() => {
  try {
    if (layerFilter.value === "community") {
      return [...mineCommunityItems.value, ...othersCommunityItems.value];
    }
    const list = filteredCatalogItems.value;
    if (layerFilter.value === "user") {
      return list.filter((s) => s.layer === "user");
    }
    if (layerFilter.value === "platform") {
      return list.filter((s) => s.layer === "platform");
    }
    const userItems = list.filter((s) => s.layer === "user");
    const platformItems = list.filter((s) => s.layer === "platform");
    return [...userItems, ...platformItems, ...communityFiltered.value];
  } catch {
    return [];
  }
});

const hasVisibleSkills = computed(() => visibleSkills.value.length > 0);
const behindCount = computed(() => items.value.filter((s) => s.behind_upstream).length);
const userSkillCount = computed(
  () => catalogItems.value.filter((s) => s.layer === "user").length,
);
const platformSkillCount = computed(
  () => catalogItems.value.filter((s) => s.layer === "platform").length,
);
const communitySkillCount = computed(() => communityCatalogTotal.value);
const totalSkillCount = computed(
  () => userSkillCount.value + platformSkillCount.value + communitySkillCount.value,
);

const layerTabs = computed(() => [
  { id: "all" as const, label: t("portal.skills.filterAll") },
  { id: "user" as const, label: t("portal.skills.filterUser") },
  { id: "platform" as const, label: t("portal.skills.filterPlatform") },
  { id: "community" as const, label: t("portal.skills.filterCommunity") },
]);

function skillOriginLabel(skill: SkillItem): string {
  if (skill.layer === "user") return t("portal.skills.layerUser");
  if (skill.layer === "platform") return t("portal.skills.layerPlatform");
  return t("portal.skills.layerCommunity");
}

function isSkillCardEnabled(skill: SkillItem): boolean {
  if (skill.layer === "user") return isUserEnabled(skill);
  if (skill.layer === "platform") return isPlatformUserEnabled(skill);
  return Boolean(skill.enabled);
}

function isSkillSwitchDisabled(skill: SkillItem): boolean {
  if (busyId.value === skill.skill_id) return true;
  if (skill.layer === "platform" && !isPlatformGloballyEnabled(skill)) return true;
  return false;
}

function skillSwitchTitle(skill: SkillItem): string {
  const enabled = isSkillCardEnabled(skill);
  if (skill.layer === "community") {
    return enabled ? t("portal.skills.communityDisable") : t("portal.skills.communityEnable");
  }
  return enabled ? t("common.disable") : t("common.enable");
}

function toggleSkillCardEnabled(skill: SkillItem): Promise<void> {
  if (skill.layer === "user") return toggleUserEnabled(skill);
  if (skill.layer === "platform") return togglePlatformUserEnabled(skill);
  return toggleCommunityEnabled(skill);
}

function setLayerFilter(next: LayerFilter) {
  layerFilter.value = next;
  closeMenu();
}

function publishedCommunityForUserSkill(userSkillId: string): SkillItem | undefined {
  return communityItems.value.find(
    (s) => s.is_publisher && (s.source_skill_id === userSkillId || s.skill_id === userSkillId),
  );
}

function isPublishedByMe(skillId: string): boolean {
  return Boolean(publishedCommunityForUserSkill(skillId));
}

function latestPublishRequest(skillId: string): CommunityPublishRequest | undefined {
  return myPublishRequests.value.find(
    (item) => item.skill_id === skillId || item.source_skill_id === skillId,
  );
}

function isCommunityPending(skillId: string): boolean {
  return latestPublishRequest(skillId)?.status === "submitted";
}

function communityPublishLabel(skill: SkillItem): string {
  if (isCommunityPending(skill.skill_id)) {
    return isPublishedByMe(skill.skill_id)
      ? t("portal.skills.updatePending")
      : t("portal.skills.publishPending");
  }
  const latest = latestPublishRequest(skill.skill_id);
  if (latest?.status === "rejected" && !isPublishedByMe(skill.skill_id)) {
    return t("portal.skills.resubmitCommunity");
  }
  return isPublishedByMe(skill.skill_id)
    ? t("portal.skills.updateCommunity")
    : t("portal.skills.publishToCommunity");
}

function requestStatusLabel(status: string): string {
  return tEnum("enums.skillRequestStatus", status);
}

async function reloadAll() {
  const tasks: Promise<unknown>[] = [
    refresh(),
    refreshCommunity({
      q: searchQuery.value,
      sort: communitySort.value,
      limit: communityPageSize,
      offset: communityOffset.value,
    }),
    refreshMyPublishRequests(),
  ];
  if (enableReviewFeatures.value) {
    tasks.push(
      fetchMyChangeRequests()
        .then((v) => { myRequests.value = v; })
        .catch(() => { myRequests.value = []; }),
    );
  }
  await Promise.all(tasks);
  if (enableReviewFeatures.value && auth.isAdmin) {
    adminRequests.value = await fetchAdminChangeRequests(
      adminStatusFilter.value === "all" ? undefined : adminStatusFilter.value,
    ).catch(() => []);
  }
}

let _communitySearchTimer: ReturnType<typeof setTimeout> | null = null;
watch([searchQuery, communitySort], () => {
  communityOffset.value = 0;
  if (_communitySearchTimer) clearTimeout(_communitySearchTimer);
  _communitySearchTimer = setTimeout(() => {
    void refreshCommunity({
      q: searchQuery.value,
      sort: communitySort.value,
      limit: communityPageSize,
      offset: 0,
    });
  }, 250);
});

async function setCommunityPage(nextPage: number) {
  const bounded = Math.min(Math.max(1, nextPage), communityPageCount.value);
  communityOffset.value = (bounded - 1) * communityPageSize;
  await refreshCommunity({
    q: searchQuery.value,
    sort: communitySort.value,
    limit: communityPageSize,
    offset: communityOffset.value,
  });
}

async function onAdminStatusChange() {
  if (!auth.isAdmin) return;
  adminRequests.value = await fetchAdminChangeRequests(
    adminStatusFilter.value === "all" ? undefined : adminStatusFilter.value,
  ).catch(() => []);
}

async function openAdminDetail(request: SkillChangeRequest) {
  adminDiff.value = { ...request };
  adminLoadingDetail.value = true;
  try {
    const detail = await fetchAdminChangeRequestDetail(request.request_id);
    adminDiff.value = detail;
  } catch {
    // keep partial info from list
  } finally {
    adminLoadingDetail.value = false;
  }
}

async function openMyRequestDetail(request: SkillChangeRequest) {
  myRequestLoading.value = true;
  myRequestDetail.value = {
    request: { ...request },
    base_content: "",
  };
  try {
    const data = await fetchMyChangeRequestDetail(request.request_id);
    myRequestDetail.value = data;
  } catch {
    // keep partial info from list
  } finally {
    myRequestLoading.value = false;
  }
}

function viewDetail(skill: SkillItem) {
  closeMenu();
  if (
    skill.community_review &&
    (!skill.community_review.listed || skill.community_review.status === "rejected")
  ) {
    reviewStatusTarget.value = skill;
    return;
  }
  router.push(`/skills/${encodeURIComponent(skill.skill_id)}?layer=${skill.layer}`);
}

function personalSkillIdForCommunity(skill: {
  skill_id: string;
  source_skill_id?: string | null;
}): string {
  return skill.source_skill_id || skill.skill_id;
}

function hasPersonalSkill(skillOrId: SkillItem | string): boolean {
  const targetId =
    typeof skillOrId === "string" ? skillOrId : personalSkillIdForCommunity(skillOrId);
  return items.value.some((item) => item.layer === "user" && item.skill_id === targetId);
}

function isLiveCommunity(skill: SkillItem): boolean {
  return skill.layer === "community" && skill.community_review?.listed !== false;
}

function openReviewStatus(skill: SkillItem) {
  closeMenu();
  reviewStatusTarget.value = skill;
}

function viewPersonalSkill(skill: SkillItem) {
  closeMenu();
  reviewStatusTarget.value = null;
  const personalId = personalSkillIdForCommunity(skill);
  if (!hasPersonalSkill(personalId)) {
    flash(t("portal.skills.personalSkillMissing"), "err");
    return;
  }
  router.push(`/skills/${encodeURIComponent(personalId)}?layer=user`);
}

async function resubmitFromCommunity(skill: SkillItem) {
  closeMenu();
  const personalId = personalSkillIdForCommunity(skill);
  if (!hasPersonalSkill(personalId)) {
    flash(t("portal.skills.personalSkillMissing"), "err");
    return;
  }
  reviewStatusTarget.value = null;
  await publishSkillById(personalId, skill.skill_id);
}

function onInstalled() {
  showInstallDialog.value = false;
  flash(t("portal.skills.installSuccess"));
  void reloadAll();
}

onMounted(() => {
  document.addEventListener("click", handleDocClick);
  void reloadAll();
});

onUnmounted(() => {
  document.removeEventListener("click", handleDocClick);
  if (_communitySearchTimer) clearTimeout(_communitySearchTimer);
});

function isPlatformGloballyEnabled(skill: SkillItem): boolean {
  return (skill.global_enabled ?? true) !== false;
}

function isPlatformUserEnabled(skill: SkillItem): boolean {
  return (skill.user_enabled ?? skill.enabled) !== false;
}

function isUserEnabled(skill: SkillItem): boolean {
  return skill.enabled !== false;
}

function skillMenuId(skill: SkillItem): string {
  return `${skill.layer}:${skill.skill_id}`;
}

function toggleMenu(skill: SkillItem) {
  const id = skillMenuId(skill);
  openMenuId.value = openMenuId.value === id ? null : id;
}

function closeMenu() {
  openMenuId.value = null;
}

function skillMenuItems(skill: SkillItem): AtlasMenuItem[] {
  const list: AtlasMenuItem[] = [];
  if (skill.layer === "user") {
    list.push({
      id: "publish",
      icon: "i-globe",
      label: communityPublishLabel(skill),
      disabled: busyId.value === skill.skill_id || isCommunityPending(skill.skill_id),
    });
    if (isPublishedByMe(skill.skill_id)) {
      list.push({
        id: "unpublish",
        icon: "i-trash",
        label: t("portal.skills.unpublishCommunity"),
        danger: true,
      });
    }
    if (enableReviewFeatures.value && skill.behind_upstream) {
      list.push({ id: "diff", icon: "i-branch", label: t("portal.skills.viewDiff") });
    }
    if (enableReviewFeatures.value && skill.forked_from) {
      list.push({ id: "submit", icon: "i-upload", label: t("portal.skills.submitToPlatform") });
    }
    list.push({
      id: "delete",
      icon: "i-trash",
      label: t("portal.skills.deleteButton"),
      danger: true,
      separator: true,
    });
    return list;
  }
  if (skill.layer === "community") {
    if (skill.is_publisher && skill.community_review?.status === "rejected") {
      list.push({
        id: "rejectReason",
        icon: "i-doc",
        label: t("portal.skills.viewRejectReason"),
      });
    }
    if (skill.is_publisher && hasPersonalSkill(skill)) {
      list.push({
        id: "viewPersonal",
        icon: "i-eye",
        label: t("portal.skills.viewUserVersion"),
      });
    }
    if (
      skill.is_publisher &&
      skill.community_review?.status === "rejected" &&
      hasPersonalSkill(skill)
    ) {
      list.push({
        id: "resubmit",
        icon: "i-globe",
        label: t("portal.skills.resubmitCommunity"),
        disabled: busyId.value === skill.skill_id,
      });
    }
    if (isLiveCommunity(skill) && skill.is_publisher) {
      list.push({
        id: "unpublish",
        icon: "i-trash",
        label: t("portal.skills.unpublishCommunity"),
        danger: true,
        separator: list.length > 0,
      });
    }
    if (isLiveCommunity(skill) && !skill.is_publisher) {
      list.push({
        id: "fork",
        icon: "i-branch",
        label: skill.forked
          ? t("portal.skills.alreadyForked")
          : t("portal.skills.forkToMine"),
        disabled: busyId.value === skill.skill_id || Boolean(skill.forked),
      });
    }
    return list;
  }
  list.push({
    id: "fork",
    icon: "i-branch",
    label: t("admin.skills.fork"),
    disabled: busyId.value === skill.skill_id || !isPlatformGloballyEnabled(skill),
  });
  return list;
}

function onSkillMenu(skill: SkillItem, id: string) {
  closeMenu();
  if (id === "publish") void publishSkill(skill);
  else if (id === "unpublish") openUnpublishConfirm(skill);
  else if (id === "diff") void showDiff(skill);
  else if (id === "submit") openSubmit(skill);
  else if (id === "delete") openDeleteConfirm(skill);
  else if (id === "rejectReason") openReviewStatus(skill);
  else if (id === "viewPersonal") viewPersonalSkill(skill);
  else if (id === "resubmit") void resubmitFromCommunity(skill);
  else if (id === "fork") void forkSkill(skill);
}

function openDeleteConfirm(skill: SkillItem) {
  closeMenu();
  deleteConfirmTarget.value = skill;
}

function handleDocClick(event: MouseEvent) {
  if (openMenuId.value === null) return;
  const target = event.target as HTMLElement;
  if (target.closest(".sk-menu-wrap")) return;
  closeMenu();
}

async function toggleUserEnabled(skill: SkillItem) {
  closeMenu();
  busyId.value = skill.skill_id;
  try {
    const next = skill.enabled === false;
    await setUserEnabled(skill.skill_id, next);
    const label = skill.name || skill.skill_id;
    flash(
      next
        ? t("portal.skills.userEnabledNotice", { id: label })
        : t("portal.skills.userDisabledNotice", { id: label }),
    );
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.toggleFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function togglePlatformUserEnabled(skill: SkillItem) {
  closeMenu();
  busyId.value = skill.skill_id;
  try {
    const next = !isPlatformUserEnabled(skill);
    await setUserEnabled(skill.skill_id, next, "platform");
    const label = skill.name || skill.skill_id;
    flash(
      next
        ? t("portal.skills.platformUserEnabledNotice", { id: label })
        : t("portal.skills.platformUserDisabledNotice", { id: label }),
    );
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.toggleFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function toggleCommunityEnabled(skill: SkillItem) {
  closeMenu();
  busyId.value = skill.skill_id;
  try {
    const next = !Boolean(skill.enabled);
    await setCommunitySkillEnabled(skill.skill_id, next);
    const label = skill.name || skill.skill_id;
    flash(
      next
        ? t("portal.skills.communityEnabledNotice", { id: label })
        : t("portal.skills.communityDisabledNotice", { id: label }),
    );
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.toggleFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function forkSkill(skill: SkillItem) {
  closeMenu();
  busyId.value = skill.skill_id;
  try {
    if (skill.layer === "community") {
      await forkCommunity(skill.skill_id);
    } else {
      await fork(skill.skill_id);
    }
    flash(
      skill.layer === "community"
        ? t("portal.skills.communityForkDone")
        : t("admin.skills.forkDone"),
    );
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.forkFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function publishSkillById(personalSkillId: string, cardBusyId?: string) {
  closeMenu();
  busyId.value = cardBusyId || personalSkillId;
  flash(t("portal.skills.publishSubmitting"), "info");
  try {
    await publishToCommunity(personalSkillId);
    flash(t("portal.skills.publishSuccess"));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.publishFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function publishSkill(skill: SkillItem) {
  await publishSkillById(skill.skill_id, skill.skill_id);
}

function openUnpublishConfirm(skill: SkillItem) {
  closeMenu();
  unpublishConfirmTarget.value = skill;
}

async function confirmUnpublish(skill: SkillItem) {
  busyId.value = skill.skill_id;
  try {
    const communityId =
      skill.layer === "user"
        ? (publishedCommunityForUserSkill(skill.skill_id)?.skill_id ?? skill.skill_id)
        : skill.skill_id;
    await unpublishFromCommunity(communityId);
    unpublishConfirmTarget.value = null;
    flash(t("portal.skills.unpublishSuccess"));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.unpublishFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function showDiff(skill: SkillItem) {
  try {
    diffStatus.value = await fetchForkStatus(skill.skill_id);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.diffFailed"), "err");
  }
}

function openSubmit(skill: SkillItem) {
  submitTarget.value = skill;
  submitReason.value = "";
}

async function doSubmit() {
  if (!submitTarget.value) return;
  busyId.value = submitTarget.value.skill_id;
  try {
    await submitChangeRequest(submitTarget.value.skill_id, submitReason.value.trim());
    submitTarget.value = null;
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.submitFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function review(request: SkillChangeRequest & { proposed_content?: string }, decision: "approve" | "reject") {
  busyId.value = request.request_id;
  try {
    await reviewChangeRequest(request.request_id, decision);
    adminDiff.value = null;
    await reloadAll();
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.reviewFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function confirmDelete(skill: SkillItem) {
  busyId.value = skill.skill_id;
  try {
    await remove(skill.skill_id);
    deleteConfirmTarget.value = null;
    flash(t("common.deleted"));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("common.error.deleteSkill"), "err");
  } finally {
    busyId.value = null;
  }
}
</script>

<template>
  <main class="main skill-catalog">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <h1>{{ t("portal.skills.title") }}</h1>
          <div class="pagehead-actions">
            <div class="minirow">
              <div class="m">
                <div class="v">{{ totalSkillCount }}</div>
                <div class="l">{{ t("portal.skills.filterAll") }}</div>
              </div>
              <div class="m">
                <div class="v">{{ userSkillCount }}</div>
                <div class="l">{{ t("portal.skills.layerUser") }}</div>
              </div>
              <div class="m">
                <div class="v">{{ platformSkillCount }}</div>
                <div class="l">{{ t("portal.skills.layerPlatform") }}</div>
              </div>
              <div class="m">
                <div class="v">{{ communitySkillCount }}</div>
                <div class="l">{{ t("portal.skills.layerCommunity") }}</div>
              </div>
              <div v-if="enableReviewFeatures" class="m">
                <div class="v">{{ behindCount }}</div>
                <div class="l">{{ t("portal.skills.statBehind") }}</div>
              </div>
            </div>
            <button type="button" class="btn primary pill" @click="showInstallDialog = true">
              {{ t("portal.skills.installTitle") }}
            </button>
          </div>
        </div>
        <div class="sk-toolbar">
          <AtlasSearch
            v-model="searchQuery"
            class="pagehead-search"
            :placeholder="t('portal.skills.searchPlaceholder')"
          />
          <AtlasPillSwitch
            :count="layerTabs.length"
            :index="layerTabs.findIndex((tab) => tab.id === layerFilter)"
          >
            <button
              v-for="tab in layerTabs"
              :key="tab.id"
              type="button"
              role="tab"
              :class="{ active: layerFilter === tab.id }"
              :aria-selected="layerFilter === tab.id"
              @click.stop="setLayerFilter(tab.id)"
            >
              {{ tab.label }}
            </button>
          </AtlasPillSwitch>
          <div v-if="layerFilter === 'community'" class="sk-sort">
            <AtlasSelect
              :model-value="communitySort"
              size="sm"
              :options="communitySortOptions"
              :aria-label="t('portal.skills.communitySortLabel')"
              :menu-min-width="160"
              @update:model-value="setCommunitySort"
            />
          </div>
        </div>
      </div>

      <div class="wrap">

        <!-- 我的变更请求 -->
        <section v-if="enableReviewFeatures && myRequests.length" class="sk-proposals">
          <h2><AtlasIcon name="i-branch" size="sm" /> {{ t("portal.skills.myRequestsTitle") }}</h2>
          <div v-for="request in myRequests" :key="request.request_id" class="sk-proposal">
            <div class="sk-prop-head">
              <span class="tag mono">{{ request.skill_id }}</span>
              <span class="tag" :class="{ ok: request.status === 'approved', err: request.status === 'rejected' }">
                {{ requestStatusLabel(request.status) || request.status }}
              </span>
              <span class="mono sk-id">
                {{ t("portal.skills.basedOn", { version: request.base_version }) }}
              </span>
              <div class="spacer" />
              <button class="btn sk-btn" @click="openMyRequestDetail(request)">
                {{ t("portal.skills.viewChanges") }}
              </button>
            </div>
            <div v-if="request.reason" class="sk-prop-reason">{{ request.reason }}</div>
            <div v-if="request.review_comment" class="sk-prop-reason">
              <strong>{{ t("portal.skills.reviewComment") }}:</strong> {{ request.review_comment }}
            </div>
          </div>
        </section>

        <!-- Admin 审核列表 -->
        <section v-if="enableReviewFeatures && auth.isAdmin" class="sk-proposals">
          <div class="sk-prop-head">
            <h2><AtlasIcon name="i-shield" size="sm" /> {{ t("admin.skills.requestsTitle") }}</h2>
            <div class="spacer" />
            <AtlasPillSwitch
              :count="4"
              :index="
                adminStatusFilter === 'submitted'
                  ? 1
                  : adminStatusFilter === 'approved'
                    ? 2
                    : adminStatusFilter === 'rejected'
                      ? 3
                      : 0
              "
            >
              <button
                type="button"
                :class="{ active: adminStatusFilter === 'all' }"
                @click="adminStatusFilter = 'all'; onAdminStatusChange()"
              >
                {{ t("common.all") }}
              </button>
              <button
                type="button"
                :class="{ active: adminStatusFilter === 'submitted' }"
                @click="adminStatusFilter = 'submitted'; onAdminStatusChange()"
              >
                {{ t("enums.skillRequestStatus.submitted") }}
              </button>
              <button
                type="button"
                :class="{ active: adminStatusFilter === 'approved' }"
                @click="adminStatusFilter = 'approved'; onAdminStatusChange()"
              >
                {{ t("enums.skillRequestStatus.approved") }}
              </button>
              <button
                type="button"
                :class="{ active: adminStatusFilter === 'rejected' }"
                @click="adminStatusFilter = 'rejected'; onAdminStatusChange()"
              >
                {{ t("enums.skillRequestStatus.rejected") }}
              </button>
            </AtlasPillSwitch>
          </div>
          <div v-if="!adminRequests.length" class="sk-prop-reason">
            {{ t("common.empty") }}
          </div>
          <div v-for="request in adminRequests" :key="request.request_id" class="sk-proposal">
            <div class="sk-prop-head">
              <span class="tag mono">{{ request.skill_id }}</span>
              <span class="tag" :class="{ ok: request.status === 'approved', err: request.status === 'rejected' }">
                {{ requestStatusLabel(request.status) || request.status }}
              </span>
              <span class="mono sk-id">
                {{ t("portal.skills.basedOn", { version: request.base_version }) }} · {{ adminUserName(request) }}
              </span>
              <div class="spacer" />
              <button class="btn sk-btn" @click="openAdminDetail(request)">
                {{ t("portal.skills.viewDiff") }}
              </button>
              <template v-if="request.status === 'submitted'">
                <button
                  class="btn sk-btn"
                  :disabled="busyId === request.request_id"
                  @click="review(request, 'reject')"
                >
                  {{ t("admin.skills.reject") }}
                </button>
                <button
                  class="btn primary sk-btn"
                  :disabled="busyId === request.request_id"
                  @click="review(request, 'approve')"
                >
                  {{ t("admin.skills.merge") }}
                </button>
              </template>
            </div>
            <div v-if="request.reason" class="sk-prop-reason">{{ request.reason }}</div>
          </div>
        </section>

        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading" class="state">{{ t("common.loading") }}</div>
        <div v-else-if="!hasVisibleSkills" class="state">
          <AtlasIcon name="i-skill" />
          <div>
            {{
              searchQuery.trim()
                ? t("portal.skills.noMatch")
                : layerFilter === "community"
                  ? t("portal.skills.communityEmpty")
                  : t("portal.skills.empty")
            }}
          </div>
        </div>

        <div v-else class="sk-grid-wrap">
          <div class="cardgrid">
            <article
              v-for="skill in visibleSkills"
              :key="skillMenuId(skill)"
              class="skill-card"
              :class="{ 'has-menu': openMenuId === skillMenuId(skill) }"
              role="button"
              tabindex="0"
              @click="viewDetail(skill)"
              @keydown.enter="viewDetail(skill)"
            >
              <div class="sk-top">
                <h3 :title="skill.name">{{ skill.name }}</h3>
                <div class="sk-card-control" @click.stop @keydown.stop>
                  <span
                    v-if="skill.community_review?.status === 'submitted'"
                    class="sk-active-status"
                    data-state="warn"
                  >
                    {{ t("portal.skills.publishPending") }}
                  </span>
                  <span
                    v-else-if="skill.community_review?.status === 'rejected'"
                    class="sk-active-status"
                    data-state="disabled"
                  >
                    {{ t("portal.skills.publishRejected") }}
                  </span>
                  <button
                    v-else
                    type="button"
                    class="sk-switch"
                    role="switch"
                    :aria-checked="isSkillCardEnabled(skill)"
                    :aria-label="skillSwitchTitle(skill)"
                    :title="skillSwitchTitle(skill)"
                    :disabled="isSkillSwitchDisabled(skill)"
                    @click="toggleSkillCardEnabled(skill)"
                  >
                    <span class="sk-switch-track" aria-hidden="true">
                      <span class="sk-switch-thumb" />
                    </span>
                  </button>
                  <div v-if="skillMenuItems(skill).length" class="sk-menu-wrap">
                    <button
                      type="button"
                      class="sk-menu-btn"
                      :class="{ active: openMenuId === skillMenuId(skill) }"
                      :aria-label="t('common.moreActions')"
                      @click="toggleMenu(skill)"
                    >
                      <AtlasIcon name="i-dots" size="sm" />
                    </button>
                    <AtlasMenu
                      v-if="openMenuId === skillMenuId(skill)"
                      class="sk-dropdown"
                      :items="skillMenuItems(skill)"
                      @select="onSkillMenu(skill, $event)"
                    />
                  </div>
                </div>
              </div>

              <p class="sk-desc">{{ skill.description || t("portal.skills.noDescription") }}</p>

              <div class="sk-foot">
                <div class="sk-foot-row">
                  <div class="sk-origin">
                    <span class="sk-layer-tag" :data-layer="skill.layer">
                      {{ skillOriginLabel(skill) }}
                    </span>
                    <span v-if="cardUpdatedLabel(skill)" class="sk-updated">
                      {{ cardUpdatedLabel(skill) }}
                    </span>
                  </div>
                </div>
              </div>
            </article>
          </div>
          <nav
            v-if="layerFilter === 'community' && communityPageCount > 1"
            class="community-pagination"
            :aria-label="t('portal.skills.communityPagination')"
          >
            <button
              type="button"
              class="btn sk-btn"
              :disabled="communityPage <= 1"
              @click="setCommunityPage(communityPage - 1)"
            >
              {{ t("portal.skills.communityPreviousPage") }}
            </button>
            <span>
              {{
                t("portal.skills.communityPage", {
                  page: communityPage,
                  total: communityPageCount,
                })
              }}
            </span>
            <button
              type="button"
              class="btn sk-btn"
              :disabled="communityPage >= communityPageCount"
              @click="setCommunityPage(communityPage + 1)"
            >
              {{ t("portal.skills.communityNextPage") }}
            </button>
          </nav>
        </div>
      </div>
    </div>

    <!-- upstream diff -->
    <div v-if="enableReviewFeatures && diffStatus" class="sk-overlay" @click.self="diffStatus = null">
      <div class="sk-dialog">
        <h3>
          {{ diffStatus.skill_id }} ·
          {{
            t("portal.skills.diffHeading", {
              forked: diffStatus.forked_from_version || "?",
              upstream: diffStatus.upstream_version || "?",
            })
          }}
        </h3>
        <pre class="sk-diff mono">{{ diffStatus.diff || t("portal.skills.noDiff") }}</pre>
        <div class="sk-actions">
          <button class="btn" @click="diffStatus = null">{{ t("common.close") }}</button>
        </div>
      </div>
    </div>

    <!-- 提交给平台 -->
    <div v-if="enableReviewFeatures && submitTarget" class="sk-overlay" @click.self="submitTarget = null">
      <div class="sk-dialog">
        <h3>{{ t("portal.skills.submitHeading", { name: submitTarget.name }) }}</h3>
        <p class="sk-prop-reason">
          {{
            t("portal.skills.submitHint", {
              version: submitTarget.upstream_version || submitTarget.version,
            })
          }}
        </p>
        <textarea
          v-model="submitReason"
          rows="4"
          :placeholder="t('portal.skills.reasonPlaceholder')"
          spellcheck="false"
        />
        <div class="sk-actions">
          <button class="btn" @click="submitTarget = null">{{ t("common.cancel") }}</button>
          <button class="btn primary" :disabled="busyId === submitTarget.skill_id" @click="doSubmit">
            {{ t("portal.skills.submitForReview") }}
          </button>
        </div>
      </div>
    </div>

    <!-- Install dialog -->
    <SkillInstallDialog
      :open="showInstallDialog"
      @close="showInstallDialog = false"
      @installed="onInstalled"
    />

    <!-- 我的变更请求详情（side-by-side before/after） -->
    <div v-if="enableReviewFeatures && myRequestDetail" class="sk-overlay" @click.self="myRequestDetail = null">
      <div class="sk-dialog sk-dialog-wide">
        <h3>
          {{ myRequestDetail.request.skill_id }} ·
          {{ t("portal.skills.myRequestDetail") }}
        </h3>
        <div v-if="myRequestLoading" class="sk-prop-reason">{{ t("common.loading") }}</div>
        <div v-if="myRequestDetail.request.reason" class="sk-prop-reason">
          {{ myRequestDetail.request.reason }}
        </div>
        <div v-if="myRequestDetail.request.review_comment" class="sk-prop-reason">
          <strong>{{ t("portal.skills.reviewComment") }}:</strong>
          {{ myRequestDetail.request.review_comment }}
        </div>
        <div class="sk-side-by-side">
          <div class="sk-side">
            <h4>{{ t("portal.skills.beforeLabel") }}</h4>
            <pre class="sk-diff mono sk-side-pre">{{ myRequestDetail.base_content || t("portal.skills.noContent") }}</pre>
          </div>
          <div class="sk-side">
            <h4>{{ t("portal.skills.afterLabel") }}</h4>
            <pre class="sk-diff mono sk-side-pre">{{ myRequestDetail.request.proposed_content || t("portal.skills.noContent") }}</pre>
          </div>
        </div>
        <div class="sk-actions">
          <button class="btn" @click="myRequestDetail = null">{{ t("common.close") }}</button>
        </div>
      </div>
    </div>

    <!-- admin diff -->
    <div v-if="enableReviewFeatures && adminDiff" class="sk-overlay" @click.self="adminDiff = null">
      <div class="sk-dialog">
        <h3>
          {{ adminDiff.skill_id }} ·
          {{
            t("admin.skills.requestHeading", {
              user: adminUserName(adminDiff),
              version: adminDiff.base_version,
            })
          }}
        </h3>
        <p v-if="adminDiff.reason" class="sk-prop-reason">{{ adminDiff.reason }}</p>
        <div v-if="adminLoadingDetail" class="sk-prop-reason">{{ t("common.loading") }}</div>
        <div class="sk-diff-sections">
          <div v-if="adminDiff.diff" class="sk-diff-block">
            <h4>{{ t("admin.skills.diffLabel") }}</h4>
            <pre class="sk-diff mono">{{ adminDiff.diff }}</pre>
          </div>
          <div v-if="adminDiff.proposed_content" class="sk-diff-block">
            <h4>{{ t("admin.skills.fullContentLabel") }}</h4>
            <pre class="sk-diff mono">{{ adminDiff.proposed_content }}</pre>
          </div>
        </div>
        <div class="sk-actions">
          <button class="btn" @click="adminDiff = null">{{ t("common.close") }}</button>
          <template v-if="adminDiff.status === 'submitted'">
            <button class="btn" @click="review(adminDiff, 'reject')">{{ t("admin.skills.reject") }}</button>
            <button class="btn primary" @click="review(adminDiff, 'approve')">
              {{ t("admin.skills.merge") }}
            </button>
          </template>
        </div>
      </div>
    </div>

    <AtlasAlertDialog
      :open="deleteConfirmTarget != null"
      :title="t('portal.skills.deleteButton')"
      status="danger"
      confirm-variant="danger"
      :confirm-label="t('portal.skills.deleteButton')"
      :cancel-label="t('common.cancel')"
      :busy="busyId === deleteConfirmTarget?.skill_id"
      dismissible
      @cancel="deleteConfirmTarget = null"
      @confirm="deleteConfirmTarget && confirmDelete(deleteConfirmTarget)"
    >
      <p>{{ deleteConfirmTarget ? t("portal.skills.deleteConfirm", { name: deleteConfirmTarget.name }) : "" }}</p>
    </AtlasAlertDialog>

    <AtlasAlertDialog
      :open="unpublishConfirmTarget != null"
      :title="t('portal.skills.unpublishCommunity')"
      status="warning"
      confirm-variant="danger"
      :confirm-label="t('portal.skills.unpublishCommunity')"
      :cancel-label="t('common.cancel')"
      :busy="busyId === unpublishConfirmTarget?.skill_id"
      dismissible
      @cancel="unpublishConfirmTarget = null"
      @confirm="unpublishConfirmTarget && confirmUnpublish(unpublishConfirmTarget)"
    >
      <p>{{ unpublishConfirmTarget ? t("portal.skills.unpublishConfirm", { name: unpublishConfirmTarget.name }) : "" }}</p>
    </AtlasAlertDialog>

    <div v-if="reviewStatusTarget" class="sk-overlay" @click.self="reviewStatusTarget = null">
      <div class="sk-dialog">
        <h3>
          {{
            reviewStatusTarget.community_review?.status === "rejected"
              ? t("portal.skills.rejectReasonTitle")
              : t("portal.skills.publishPending")
          }}
        </h3>
        <p class="sk-prop-reason">{{ reviewStatusTarget.name || reviewStatusTarget.skill_id }}</p>
        <p
          v-if="reviewStatusTarget.community_review?.status === 'rejected'"
          class="sk-review-reason"
        >
          {{ reviewStatusTarget.community_review.admin_comment || t("portal.skills.rejectReasonEmpty") }}
        </p>
        <p v-else class="sk-prop-reason">{{ t("portal.skills.pendingReviewHint") }}</p>
        <div class="sk-actions">
          <button type="button" class="btn" @click="reviewStatusTarget = null">
            {{ t("common.close") }}
          </button>
          <button
            v-if="hasPersonalSkill(reviewStatusTarget)"
            type="button"
            class="btn"
            @click="viewPersonalSkill(reviewStatusTarget)"
          >
            {{ t("portal.skills.viewUserVersion") }}
          </button>
          <button
            v-if="reviewStatusTarget.community_review?.status === 'rejected' && hasPersonalSkill(reviewStatusTarget)"
            type="button"
            class="btn primary"
            :disabled="busyId === reviewStatusTarget.skill_id"
            @click="resubmitFromCommunity(reviewStatusTarget)"
          >
            {{ t("portal.skills.resubmitCommunity") }}
          </button>
        </div>
      </div>
    </div>

  </main>
</template>

<style scoped>
.sk-grid-wrap {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.community-pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--muted);
  font-size: 13px;
}
.sk-review-reason {
  margin: 0 0 12px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: color-mix(in srgb, var(--ink) 4%, var(--bg));
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}
.sk-proposals {
  margin-bottom: 18px;
  border: 1px solid var(--line, #3333);
  border-radius: 10px;
  padding: 12px 14px;
}
.sk-proposals h2 {
  margin: 0 0 10px;
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.sk-proposal {
  padding: 8px 0;
  border-top: 1px solid var(--line, #3333);
}
.sk-proposal:first-of-type {
  border-top: none;
}
.sk-prop-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sk-prop-reason {
  margin-top: 4px;
  font-size: 12px;
  color: var(--muted-2, #888);
  line-height: 1.5;
}
.sk-overlay {
  position: fixed;
  inset: 0;
  background: rgb(0 0 0 / 45%);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 60;
}
.tag.ok {
  color: var(--ok, #2f9e44);
  border-color: color-mix(in srgb, var(--ok, #2f9e44) 35%, transparent);
}
.sk-dialog {
  width: min(760px, 94vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  color: var(--ink);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 18px;
  box-shadow: var(--shadow-lg);
}
.sk-dialog h3 {
  margin: 0 0 10px;
  font-size: 14px;
}
.sk-dialog textarea {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface-2);
  color: var(--ink);
  font: inherit;
  resize: vertical;
}
.sk-diff {
  flex: 1;
  overflow: auto;
  border: 1px solid var(--line, #3333);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
}
.sk-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}
.sk-dialog-wide {
  width: min(1100px, 94vw);
  max-height: 84vh;
}
.sk-side-by-side {
  display: flex;
  gap: 12px;
  flex: 1;
  min-height: 0;
}
.sk-side {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.sk-side h4 {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--muted-2, #888);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}
.sk-side-pre {
  flex: 1;
  overflow: auto;
  max-height: 50vh;
}
.sk-dialog .btn.danger {
  background: var(--red, #e53e3e);
  color: #fff;
  border-color: var(--red, #e53e3e);
}
.sk-dialog .btn.danger:hover {
  opacity: 0.9;
}
.sk-btn.danger {
  color: var(--danger, var(--red, #e53e3e));
}
.sk-btn.danger:hover {
  background: color-mix(in srgb, var(--danger, var(--red, #e53e3e)) 8%, var(--bg));
  border-color: var(--line-strong);
}
.sk-diff-sections {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.sk-diff-block h4 {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--muted-2, #888);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}
</style>
