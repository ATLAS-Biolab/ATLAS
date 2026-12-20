<template>
  <div class="admin-skills skill-catalog">
    <div class="pagehead">
      <div class="pagehead-row">
        <h1>{{ t("admin.routes.skills") }}</h1>
        <div class="pagehead-actions">
          <button
            type="button"
            class="atlas-btn atlas-btn-primary"
            :disabled="busy"
            @click="openFreshUpload(activeSection === 'agent' ? 'agent' : 'platform')"
          >
            <AtlasIcon name="i-plus" size="sm" />
            {{ activeSection === "agent" ? t("admin.skills.agentUpload") : t("admin.skills.upload") }}
          </button>
        </div>
      </div>

      <AtlasPillSwitch
        class="section-switch"
        :count="sectionTabs.length"
        :index="sectionTabs.findIndex((tab) => tab.id === activeSection)"
      >
        <button
          v-for="tab in sectionTabs"
          :key="tab.id"
          type="button"
          :class="{ active: activeSection === tab.id }"
          @click="activeSection = tab.id"
        >
          {{ tab.label }}
          <span
            v-if="tab.count !== null"
            class="sk-tab-count"
            :class="{ 'is-alert': tab.alert && tab.count > 0 }"
          >
            {{ tab.count }}
          </span>
        </button>
      </AtlasPillSwitch>

      <div class="skills-toolbar">
        <AtlasSearch
          v-model="searchQuery"
          class="toolbar-search"
          :placeholder="t('admin.skills.searchPlaceholder')"
        />
        <div class="toolbar-filter">
          <AtlasSelect
            v-if="activeSection === 'platform'"
            :model-value="platformFilter"
            :options="platformFilterOptions"
            size="sm"
            :aria-label="t('admin.skills.colStatus')"
            @update:model-value="platformFilter = $event as PlatformFilter"
          />
          <AtlasSelect
            v-else-if="activeSection === 'review'"
            :model-value="reviewStatusFilter"
            :options="reviewFilterOptions"
            size="sm"
            :aria-label="t('admin.skills.colStatus')"
            @update:model-value="reviewStatusFilter = $event as ReviewStatusFilter"
          />
          <AtlasSelect
            v-else-if="activeSection === 'community'"
            :model-value="communityStatusFilter"
            :options="communityFilterOptions"
            size="sm"
            :aria-label="t('admin.skills.colStatus')"
            @update:model-value="communityStatusFilter = $event as CommunityStatusFilter"
          />
          <AtlasSelect
            v-else-if="activeSection === 'cr'"
            :model-value="crStatusFilter"
            :options="crFilterOptions"
            size="sm"
            :aria-label="t('admin.skills.colStatus')"
            @update:model-value="crStatusFilter = $event as CrStatusFilter"
          />
        </div>
      </div>
    </div>

    <div class="wrap">
      <p v-if="error" class="state err">{{ error }}</p>
      <div v-else-if="loading" class="state">{{ t("common.loading") }}</div>
      <AdminAgentSkillsTable
        v-else-if="activeSection === 'agent'"
        :items="agentFiltered"
        :busy="busy"
        :busy-id="busyId"
        @overwrite="openOverwriteUpload($event, 'agent')"
        @download="downloadAgentSkill"
        @delete="openAgentSkillDelete"
      />

      <AdminSkillReviewQueue
        v-else-if="activeSection === 'review'"
        :items="reviewFiltered"
        :opening-id="reviewOpeningId"
        :empty-text="reviewEmptyLabel"
        @open="openReview"
      />

      <AdminCommunityListingsTable
        v-else-if="activeSection === 'community'"
        :items="communityFiltered"
        :busy="busy"
        :busy-id="busyId"
        @view="openCommunityDetail"
        @promote="openGovernance($event, 'promote')"
        @takedown="openGovernance($event, 'takedown')"
        @restore="restoreCommunityListing"
      />

      <AdminCrQueueTable
        v-else-if="activeSection === 'cr'"
        :items="crFiltered"
        @open="openCrReview"
      />
      <div v-else-if="!filtered.length" class="state">
        <AtlasIcon name="i-skill" />
        <div>{{ t("admin.skills.empty") }}</div>
      </div>

      <div v-else class="cardgrid">
        <article
          v-for="skill in filtered"
          :key="skill.skill_id"
          class="skill-card"
          :class="{
            'has-menu': openMenuId === skill.skill_id,
            deleted: skill.deleted,
          }"
          role="button"
          tabindex="0"
          @click="onCardClick(skill)"
          @keydown.enter="onCardClick(skill)"
        >
          <div class="sk-top">
            <h3 :title="skill.name">{{ skill.name || skill.skill_id }}</h3>
            <div class="sk-card-control" @click.stop @keydown.stop>
              <span v-if="skill.deleted" class="sk-active-status" data-state="deleted">
                {{ t("admin.skills.deleted") }}
              </span>
              <template v-else>
                <button
                  type="button"
                  class="sk-switch"
                  role="switch"
                  :aria-checked="isPlatformEnabled(skill)"
                  :aria-label="
                    isPlatformEnabled(skill) ? t('common.disable') : t('common.enable')
                  "
                  :title="isPlatformEnabled(skill) ? t('common.disable') : t('common.enable')"
                  :disabled="busy || busyId === skill.skill_id"
                  @click="toggleEnabled(skill)"
                >
                  <span class="sk-switch-track" aria-hidden="true">
                    <span class="sk-switch-thumb" />
                  </span>
                </button>
                <div class="sk-menu-wrap">
                  <button
                    type="button"
                    class="sk-menu-btn"
                    :class="{ active: openMenuId === skill.skill_id }"
                    :aria-label="t('common.moreActions')"
                    @click="toggleMenu(skill)"
                  >
                    <AtlasIcon name="i-dots" size="sm" />
                  </button>
                  <AtlasMenu
                    v-if="openMenuId === skill.skill_id"
                    class="sk-dropdown"
                    :items="adminSkillMenuItems(skill)"
                    @select="onAdminSkillMenu(skill, $event)"
                  />
                </div>
              </template>
            </div>
          </div>

          <p class="sk-desc">{{ skill.description || t("portal.skills.noDescription") }}</p>

          <div class="sk-foot" @click.stop>
            <div class="sk-foot-row">
              <div class="sk-admin-meta">
                <span class="sk-layer-tag" data-layer="platform">
                  {{ t("portal.skills.layerPlatform") }}
                </span>
                <span class="sk-updated mono" :title="skill.skill_id">
                  v{{ skill.version || "—" }}
                </span>
                <span v-if="skill.is_system_template" class="tag">
                  {{ t("admin.skills.systemTemplate") }}
                </span>
              </div>
              <button
                v-if="skill.deleted && skill.is_system_template"
                type="button"
                class="atlas-btn atlas-btn-primary sk-reset-btn"
                :disabled="busy || busyId === skill.skill_id"
                @click="resetTemplate(skill)"
              >
                {{ t("admin.skills.resetTemplate") }}
              </button>
            </div>
          </div>
        </article>
      </div>
    </div>

    <SkillInstallDialog
      :open="showUpload || overwriteTarget != null"
      :platform-only="uploadScope === 'platform'"
      :agent-only="uploadScope === 'agent'"
      :target-platform-skill="overwriteTarget"
      @close="closeUpload"
      @installed="onUploaded"
    />

    <PlatformRevisionsDialog
      v-if="revisionsTarget"
      :skill="revisionsTarget"
      @close="revisionsTarget = null"
      @rolled-back="onRolledBack"
    />

    <Teleport to="body">
      <BaseDialog
        v-if="deleteTarget"
        :open="true"
        size="sm"
        :dismissible="!busy"
        :title="t('portal.skills.deletePlatform')"
        :description="t('portal.skills.deletePlatformHint')"
        @close="deleteTarget = null"
      >
        <p class="delete-confirm-hint mono">
          {{ t("portal.skills.deletePlatformConfirmHint", { id: deleteTarget.skill_id }) }}
        </p>
        <input
          v-model="deleteConfirm"
          class="atlas-input"
          :placeholder="deleteTarget.skill_id"
        />
        <template #footer>
          <button type="button" class="atlas-btn" :disabled="busy" @click="deleteTarget = null">
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-btn atlas-btn-danger"
            :disabled="busy || deleteConfirm.trim() !== deleteTarget.skill_id"
            @click="confirmDelete"
          >
            {{ t("portal.skills.deleteButton") }}
          </button>
        </template>
      </BaseDialog>
    </Teleport>

    <Teleport to="body">
      <BaseDialog
        v-if="agentDeleteTarget"
        :open="true"
        size="sm"
        :dismissible="!busy"
        :title="t('admin.skills.agentDeleteTitle')"
        :description="t('admin.skills.agentDeleteHint')"
        @close="agentDeleteTarget = null"
      >
        <p class="delete-confirm-hint mono">
          {{ agentDeleteTarget.name }} ({{ agentDeleteTarget.skill_id }})
        </p>
        <template #footer>
          <button
            type="button"
            class="atlas-btn"
            :disabled="busy"
            @click="agentDeleteTarget = null"
          >
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-btn atlas-btn-danger"
            :disabled="busy"
            @click="confirmAgentSkillDelete"
          >
            {{ t("common.delete") }}
          </button>
        </template>
      </BaseDialog>
    </Teleport>

    <Teleport to="body">
      <div v-if="reviewOpeningId" class="review-loading-backdrop" aria-busy="true">
        <p class="review-loading-card">{{ t("common.loading") }}</p>
      </div>
    </Teleport>

    <CommunityReviewDialog
      v-if="reviewTarget"
      :request="reviewTarget"
      :comment="reviewComment"
      :busy="busy"
      @close="closeReview"
      @approve="decideReview('approve')"
      @reject="decideReview('reject')"
      @rerun="rerunReview"
      @update:comment="reviewComment = $event"
    />

    <CommunityGovernanceDialog
      v-if="governanceTarget"
      :listing="governanceTarget.listing"
      :mode="governanceTarget.mode"
      :busy="busy"
      @close="governanceTarget = null"
      @takedown="confirmTakedown"
      @promote="confirmPromote"
    />

    <AdminCrReviewDialog
      v-if="crTarget"
      :request="crTarget"
      :comment="crComment"
      :loading="crLoadingDetail"
      :busy="busy"
      @close="closeCrReview"
      @approve="decideCr('approve')"
      @reject="decideCr('reject')"
      @update:comment="crComment = $event"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import BaseDialog from "@/components/BaseDialog.vue";
import SkillInstallDialog from "@/components/SkillInstallDialog.vue";
import AdminAgentSkillsTable from "@/components/admin/AdminAgentSkillsTable.vue";
import AdminCommunityListingsTable from "@/components/admin/AdminCommunityListingsTable.vue";
import AdminCrQueueTable from "@/components/admin/AdminCrQueueTable.vue";
import AdminCrReviewDialog from "@/components/admin/AdminCrReviewDialog.vue";
import AdminSkillReviewQueue from "@/components/admin/AdminSkillReviewQueue.vue";
import CommunityGovernanceDialog from "@/components/admin/CommunityGovernanceDialog.vue";
import CommunityReviewDialog from "@/components/admin/CommunityReviewDialog.vue";
import PlatformRevisionsDialog from "@/components/admin/PlatformRevisionsDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import {
  type AdminCommunityListing,
  type AgentSkillItem,
  type CommunityPublishRequest,
  type SkillChangeRequest,
  type SkillItem,
  useSkills,
} from "@/composables/useSkills";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { compareText } from "@/lib/formatNumber";

type AdminSection = "platform" | "agent" | "review" | "community" | "cr";
type PlatformFilter = "all" | "templates" | "disabled" | "deleted";
type ReviewStatusFilter = "all" | "submitted" | "approved" | "rejected";
type CommunityStatusFilter = "all" | "published" | "unpublished" | "taken_down";
type CrStatusFilter = "all" | "submitted" | "approved" | "rejected";

const router = useRouter();
const {
  items,
  loading,
  error,
  refresh,
  setPlatformEnabled,
  downloadPlatformPackage,
  deletePlatformSkill,
  resetSystemTemplateSkill,
  fork,
  fetchAdminCommunityRequests,
  fetchAdminCommunityRequestDetail,
  reviewCommunityPublish,
  rerunAdminCommunityReview,
  fetchAdminCommunityListings,
  takedownAdminCommunitySkill,
  restoreAdminCommunitySkill,
  promoteAdminCommunitySkill,
  fetchAdminChangeRequests,
  fetchAdminChangeRequestDetail,
  reviewChangeRequest,
  fetchAdminAgentSkills,
  downloadAdminAgentSkillPackage,
  deleteAdminAgentSkill,
} = useSkills();

const searchQuery = ref("");
const activeSection = ref<AdminSection>("platform");
const platformFilter = ref<PlatformFilter>("all");
const busy = ref(false);
const busyId = ref<string | null>(null);
const toast = useToast();
const showUpload = ref(false);
const uploadScope = ref<"platform" | "agent">("platform");
const overwriteTarget = ref<{ skill_id: string; name: string; version?: string } | null>(null);
const revisionsTarget = ref<SkillItem | null>(null);
const deleteTarget = ref<SkillItem | null>(null);
const deleteConfirm = ref("");
const openMenuId = ref<string | null>(null);

const reviewItems = ref<CommunityPublishRequest[]>([]);
const reviewStatusFilter = ref<ReviewStatusFilter>("all");
const reviewTarget = ref<CommunityPublishRequest | null>(null);
const reviewComment = ref("");
const reviewOpeningId = ref<string | null>(null);
let reviewPollTimer: number | null = null;

const communityListings = ref<AdminCommunityListing[]>([]);
const communityStatusFilter = ref<CommunityStatusFilter>("all");
const governanceTarget = ref<{
  listing: AdminCommunityListing;
  mode: "takedown" | "promote";
} | null>(null);

const crItems = ref<SkillChangeRequest[]>([]);
const crStatusFilter = ref<CrStatusFilter>("all");
const crTarget = ref<(SkillChangeRequest & { proposed_content?: string }) | null>(null);
const crComment = ref("");
const crLoadingDetail = ref(false);

const agentSkills = ref<AgentSkillItem[]>([]);
const agentSkillsLoaded = ref(false);
const agentDeleteTarget = ref<AgentSkillItem | null>(null);

const platformItems = computed(() => items.value.filter((item) => item.layer === "platform"));

const agentFiltered = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  if (!q) return agentSkills.value;
  return agentSkills.value.filter(
    (s) =>
      s.skill_id.toLowerCase().includes(q) ||
      (s.name || "").toLowerCase().includes(q) ||
      (s.description || "").toLowerCase().includes(q) ||
      s.bound_agents.some(
        (a) => a.name.toLowerCase().includes(q) || a.agent_id.toLowerCase().includes(q),
      ),
  );
});

const sectionTabs = computed(() => [
  {
    id: "platform" as const,
    label: t("admin.skills.sectionPlatform"),
    count: platformItems.value.length,
    alert: false,
  },
  {
    id: "agent" as const,
    label: t("admin.skills.sectionAgent"),
    count: agentSkillsLoaded.value ? agentSkills.value.length : null,
    alert: false,
  },
  {
    id: "review" as const,
    label: t("admin.skills.filterReview"),
    count: reviewItems.value.filter((item) => item.status === "submitted").length,
    alert: true,
  },
  {
    id: "community" as const,
    label: t("admin.skills.filterCommunity"),
    count: communityListings.value.length,
    alert: false,
  },
  {
    id: "cr" as const,
    label: t("admin.skills.filterCr"),
    count: crItems.value.filter((item) => item.status === "submitted").length,
    alert: true,
  },
]);

const platformFilterOptions = computed(() => [
  {
    value: "all",
    label: `${t("admin.skills.filterAll")} (${platformItems.value.length})`,
  },
  {
    value: "templates",
    label: `${t("admin.skills.filterTemplates")} (${platformItems.value.filter((i) => !i.deleted && i.is_system_template).length})`,
  },
  {
    value: "disabled",
    label: `${t("admin.skills.filterDisabled")} (${platformItems.value.filter((i) => !i.deleted && !isPlatformEnabled(i)).length})`,
  },
  {
    value: "deleted",
    label: `${t("admin.skills.filterDeleted")} (${platformItems.value.filter((i) => i.deleted).length})`,
  },
]);

const reviewFilterOptions = computed(() => [
  { value: "all", label: `${t("common.all")} (${reviewItems.value.length})` },
  {
    value: "submitted",
    label: `${t("enums.communityPublishStatus.submitted")} (${reviewItems.value.filter((i) => i.status === "submitted").length})`,
  },
  {
    value: "approved",
    label: `${t("enums.communityPublishStatus.approved")} (${reviewItems.value.filter((i) => i.status === "approved").length})`,
  },
  {
    value: "rejected",
    label: `${t("enums.communityPublishStatus.rejected")} (${reviewItems.value.filter((i) => i.status === "rejected").length})`,
  },
]);

const communityFilterOptions = computed(() => [
  { value: "all", label: `${t("common.all")} (${communityListings.value.length})` },
  {
    value: "published",
    label: `${t("admin.skills.communityStatusPublished")} (${communityListings.value.filter((i) => i.status === "published").length})`,
  },
  {
    value: "unpublished",
    label: `${t("admin.skills.communityStatusUnpublished")} (${communityListings.value.filter((i) => i.status === "unpublished").length})`,
  },
  {
    value: "taken_down",
    label: `${t("admin.skills.communityStatusTakenDown")} (${communityListings.value.filter((i) => i.status === "taken_down").length})`,
  },
]);

const crFilterOptions = computed(() => [
  { value: "all", label: `${t("common.all")} (${crItems.value.length})` },
  {
    value: "submitted",
    label: `${t("enums.skillRequestStatus.submitted")} (${crItems.value.filter((i) => i.status === "submitted").length})`,
  },
  {
    value: "approved",
    label: `${t("enums.skillRequestStatus.approved")} (${crItems.value.filter((i) => i.status === "approved").length})`,
  },
  {
    value: "rejected",
    label: `${t("enums.skillRequestStatus.rejected")} (${crItems.value.filter((i) => i.status === "rejected").length})`,
  },
]);

const filtered = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  const list = platformItems.value.filter((item) => {
    if (platformFilter.value === "templates" && (item.deleted || !item.is_system_template)) {
      return false;
    }
    if (platformFilter.value === "disabled" && (item.deleted || isPlatformEnabled(item))) {
      return false;
    }
    if (platformFilter.value === "deleted" && !item.deleted) return false;
    if (!q) return true;
    return (
      item.skill_id.toLowerCase().includes(q) ||
      item.name.toLowerCase().includes(q) ||
      (item.description || "").toLowerCase().includes(q)
    );
  });
  return [...list].sort((a, b) => {
    const diff = catalogRank(a) - catalogRank(b);
    if (diff !== 0) return diff;
    return compareText(a.name || a.skill_id, b.name || b.skill_id);
  });
});

const reviewEmptyLabel = computed(() => {
  if (reviewStatusFilter.value === "approved") return t("admin.skills.reviewEmptyApproved");
  if (reviewStatusFilter.value === "rejected") return t("admin.skills.reviewEmptyRejected");
  if (reviewStatusFilter.value === "submitted") return t("admin.skills.reviewEmpty");
  return t("admin.skills.reviewEmptyAll");
});

const reviewFiltered = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  const list = reviewItems.value.filter((item) => {
    if (reviewStatusFilter.value !== "all" && item.status !== reviewStatusFilter.value) {
      return false;
    }
    if (!q) return true;
    return (
      item.skill_id.toLowerCase().includes(q) ||
      item.skill_name.toLowerCase().includes(q) ||
      (item.nickname || "").toLowerCase().includes(q) ||
      item.username.toLowerCase().includes(q)
    );
  });
  return [...list].sort((a, b) => {
    const rank = reviewRank(a) - reviewRank(b);
    if (rank !== 0) return rank;
    return (
      (Date.parse(b.updated_at || b.created_at) || 0) -
      (Date.parse(a.updated_at || a.created_at) || 0)
    );
  });
});

const communityFiltered = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  return communityListings.value.filter((item) => {
    if (communityStatusFilter.value !== "all" && item.status !== communityStatusFilter.value) {
      return false;
    }
    if (!q) return true;
    return (
      item.skill_id.toLowerCase().includes(q) ||
      item.name.toLowerCase().includes(q) ||
      (item.description || "").toLowerCase().includes(q) ||
      item.publisher_username.toLowerCase().includes(q)
    );
  });
});

const crFiltered = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  return crItems.value.filter((item) => {
    if (crStatusFilter.value !== "all" && item.status !== crStatusFilter.value) {
      return false;
    }
    if (!q) return true;
    return (
      item.skill_id.toLowerCase().includes(q) ||
      item.user_id.toLowerCase().includes(q) ||
      (item.nickname || "").toLowerCase().includes(q) ||
      (item.username || "").toLowerCase().includes(q) ||
      (item.reason || "").toLowerCase().includes(q)
    );
  });
});

function catalogRank(item: SkillItem): number {
  if (item.deleted) return 3;
  if (!isPlatformEnabled(item)) return 2;
  return item.is_system_template ? 0 : 1;
}

function reviewRank(req: CommunityPublishRequest): number {
  return req.status === "submitted" ? 0 : 1;
}

function flash(message: string, tone: "ok" | "err" = "ok") {
  if (tone === "err") toast.danger(message);
  else toast.success(message);
}

function isPlatformEnabled(skill: SkillItem): boolean {
  return (skill.global_enabled ?? skill.enabled) !== false;
}

async function load() {
  const tasks: Promise<unknown>[] = [
    refresh({ includeDeleted: true }),
    loadReviews(),
    loadCommunityListings(),
    loadChangeRequests(),
  ];
  if (agentSkillsLoaded.value || activeSection.value === "agent") {
    tasks.push(loadAgentSkills());
  }
  await Promise.all(tasks);
}

async function loadAgentSkills() {
  try {
    agentSkills.value = await fetchAdminAgentSkills();
    agentSkillsLoaded.value = true;
  } catch (exc) {
    agentSkills.value = [];
    flash(exc instanceof Error ? exc.message : t("admin.skills.agentLoadFailed"), "err");
  }
}

watch(activeSection, (section) => {
  if (section === "agent" && !agentSkillsLoaded.value) {
    void loadAgentSkills();
  }
});

async function downloadAgentSkill(skill: AgentSkillItem) {
  busyId.value = skill.skill_id;
  try {
    await downloadAdminAgentSkillPackage(skill.skill_id);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.downloadFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

function openAgentSkillDelete(skill: AgentSkillItem) {
  agentDeleteTarget.value = skill;
}

async function confirmAgentSkillDelete() {
  const skill = agentDeleteTarget.value;
  if (!skill) return;
  busy.value = true;
  busyId.value = skill.skill_id;
  try {
    await deleteAdminAgentSkill(skill.skill_id);
    agentDeleteTarget.value = null;
    flash(t("admin.skills.agentDeleted", { id: skill.skill_id }));
    await loadAgentSkills();
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.agentDeleteFailed"), "err");
  } finally {
    busy.value = false;
    busyId.value = null;
  }
}

async function loadReviews() {
  try {
    reviewItems.value = await fetchAdminCommunityRequests("all");
  } catch {
    reviewItems.value = [];
  }
}

async function loadCommunityListings() {
  try {
    const res = await fetchAdminCommunityListings({ status: "all", limit: 100 });
    communityListings.value = res.items;
  } catch (exc) {
    communityListings.value = [];
    flash(exc instanceof Error ? exc.message : t("admin.skills.communityLoadFailed"), "err");
  }
}

async function loadChangeRequests() {
  try {
    crItems.value = await fetchAdminChangeRequests();
  } catch {
    crItems.value = [];
  }
}

function stopReviewPoll() {
  if (reviewPollTimer !== null) {
    window.clearTimeout(reviewPollTimer);
    reviewPollTimer = null;
  }
}

function scheduleReviewPoll(requestId: string) {
  stopReviewPoll();
  reviewPollTimer = window.setTimeout(async () => {
    reviewPollTimer = null;
    if (reviewTarget.value?.request_id !== requestId) return;
    try {
      const detail = await fetchAdminCommunityRequestDetail(requestId);
      if (reviewTarget.value?.request_id !== requestId) return;
      reviewTarget.value = detail;
      if (detail.review_in_progress) {
        scheduleReviewPoll(requestId);
      } else {
        void loadReviews();
      }
    } catch {
      // Stop polling silently on transient fetch errors; user can re-open or rerun.
    }
  }, 2500);
}

async function openReview(req: CommunityPublishRequest) {
  if (reviewOpeningId.value) return;
  stopReviewPoll();
  reviewComment.value = req.admin_comment || "";
  reviewOpeningId.value = req.request_id;
  try {
    const detail = await fetchAdminCommunityRequestDetail(req.request_id);
    reviewTarget.value = detail;
    if (detail.admin_comment) {
      reviewComment.value = detail.admin_comment;
    }
    if (detail.review_in_progress) {
      scheduleReviewPoll(detail.request_id);
    }
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.reviewFailed"), "err");
  } finally {
    reviewOpeningId.value = null;
  }
}

function closeReview() {
  stopReviewPoll();
  reviewTarget.value = null;
  reviewComment.value = "";
}

async function decideReview(decision: "approve" | "reject") {
  const req = reviewTarget.value;
  if (!req) return;
  busy.value = true;
  try {
    await reviewCommunityPublish(req.request_id, decision, reviewComment.value.trim());
    flash(
      decision === "approve"
        ? t("admin.skills.communityApproved", { id: req.skill_id })
        : t("admin.skills.communityRejected", { id: req.skill_id }),
    );
    closeReview();
    if (reviewStatusFilter.value === "submitted") {
      reviewStatusFilter.value = decision === "approve" ? "approved" : "rejected";
    }
    await Promise.all([loadReviews(), loadCommunityListings()]);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.reviewFailed"), "err");
  } finally {
    busy.value = false;
  }
}

async function rerunReview() {
  const req = reviewTarget.value;
  if (!req) return;
  busy.value = true;
  try {
    await rerunAdminCommunityReview(req.request_id);
    flash(t("admin.skills.rerunReviewStarted"));
    const [detail] = await Promise.all([
      fetchAdminCommunityRequestDetail(req.request_id),
      loadReviews(),
    ]);
    reviewTarget.value = detail;
    if (detail.review_in_progress) {
      scheduleReviewPoll(detail.request_id);
    }
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.rerunReviewFailed"), "err");
  } finally {
    busy.value = false;
  }
}

function openCommunityDetail(listing: AdminCommunityListing) {
  router.push(`/skills/${encodeURIComponent(listing.skill_id)}?layer=community&from=admin`);
}

function openGovernance(listing: AdminCommunityListing, mode: "takedown" | "promote") {
  governanceTarget.value = { listing, mode };
}

async function confirmTakedown(payload: { reason: string; purgeFiles: boolean }) {
  const target = governanceTarget.value;
  if (!target) return;
  busy.value = true;
  busyId.value = target.listing.skill_id;
  try {
    await takedownAdminCommunitySkill(
      target.listing.skill_id,
      payload.reason,
      payload.purgeFiles,
    );
    flash(t("admin.skills.takedownDone", { id: target.listing.skill_id }));
    governanceTarget.value = null;
    await loadCommunityListings();
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.takedownFailed"), "err");
  } finally {
    busy.value = false;
    busyId.value = null;
  }
}

async function confirmPromote(payload: { name?: string }) {
  const target = governanceTarget.value;
  if (!target) return;
  busy.value = true;
  busyId.value = target.listing.skill_id;
  try {
    const promoted = await promoteAdminCommunitySkill(target.listing.skill_id, payload.name);
    flash(t("admin.skills.promoteDone", { name: promoted.name, id: promoted.skill_id }));
    governanceTarget.value = null;
    await Promise.all([
      refresh({ includeDeleted: true }),
      loadCommunityListings(),
    ]);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.promoteFailed"), "err");
  } finally {
    busy.value = false;
    busyId.value = null;
  }
}

async function restoreCommunityListing(listing: AdminCommunityListing) {
  busy.value = true;
  busyId.value = listing.skill_id;
  try {
    await restoreAdminCommunitySkill(listing.skill_id);
    flash(t("admin.skills.restoreCommunityDone", { id: listing.skill_id }));
    await loadCommunityListings();
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.restoreCommunityFailed"), "err");
  } finally {
    busy.value = false;
    busyId.value = null;
  }
}

async function openCrReview(req: SkillChangeRequest) {
  crTarget.value = { ...req };
  crComment.value = req.review_comment || "";
  crLoadingDetail.value = true;
  try {
    crTarget.value = await fetchAdminChangeRequestDetail(req.request_id);
  } catch {
    // Keep partial list record if detail fetch fails
  } finally {
    crLoadingDetail.value = false;
  }
}

function closeCrReview() {
  crTarget.value = null;
  crComment.value = "";
}

async function decideCr(decision: "approve" | "reject") {
  const req = crTarget.value;
  if (!req) return;
  busy.value = true;
  try {
    await reviewChangeRequest(req.request_id, decision, crComment.value.trim());
    flash(
      decision === "approve"
        ? t("admin.skills.approved", { id: req.skill_id })
        : t("admin.skills.rejected", { id: req.skill_id }),
    );
    closeCrReview();
    await Promise.all([
      loadChangeRequests(),
      refresh({ includeDeleted: true }),
    ]);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.reviewFailed"), "err");
  } finally {
    busy.value = false;
  }
}

function openFreshUpload(scope: "platform" | "agent" = "platform") {
  uploadScope.value = scope;
  overwriteTarget.value = null;
  showUpload.value = true;
}

function openOverwriteUpload(
  skill: { skill_id: string; name: string; version?: string },
  scope: "platform" | "agent" = "platform",
) {
  openMenuId.value = null;
  uploadScope.value = scope;
  overwriteTarget.value = skill;
  showUpload.value = false;
}

function closeUpload() {
  showUpload.value = false;
  overwriteTarget.value = null;
}

function openRevisions(skill: SkillItem) {
  openMenuId.value = null;
  revisionsTarget.value = skill;
}

function onRolledBack(payload: { skill_id: string; version: string }) {
  flash(t("admin.skills.rollbackDone", { version: payload.version }));
  void refresh({ includeDeleted: true });
}

function openDetail(skill: SkillItem) {
  openMenuId.value = null;
  router.push(`/skills/${encodeURIComponent(skill.skill_id)}?layer=platform&from=admin`);
}

async function forkSkill(skill: SkillItem) {
  openMenuId.value = null;
  busyId.value = skill.skill_id;
  try {
    await fork(skill.skill_id, { includeDeleted: true });
    flash(t("admin.skills.forkDone"));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("common.error.forkSkill"), "err");
  } finally {
    busyId.value = null;
  }
}

function onCardClick(skill: SkillItem) {
  if (skill.deleted) return;
  openDetail(skill);
}

function toggleMenu(skill: SkillItem) {
  openMenuId.value = openMenuId.value === skill.skill_id ? null : skill.skill_id;
}

function adminSkillMenuItems(skill: SkillItem): AtlasMenuItem[] {
  const disabled = busy.value || busyId.value === skill.skill_id;
  const list: AtlasMenuItem[] = [
    {
      id: "overwrite",
      icon: "i-upload",
      label: t("admin.skills.overwriteUpload"),
      disabled,
    },
    {
      id: "revisions",
      icon: "i-history",
      label: t("admin.skills.revisions"),
      disabled,
    },
    {
      id: "fork",
      icon: "i-branch",
      label: t("admin.skills.fork"),
      disabled,
    },
  ];
  list.push({
    id: "download",
    icon: "i-download",
    label: t("portal.skills.downloadPackage"),
    disabled,
  });
  if (skill.is_system_template) {
    list.push({
      id: "reset",
      icon: "i-refresh",
      label: t("admin.skills.resetTemplate"),
      disabled,
    });
  }
  list.push({
    id: "delete",
    icon: "i-trash",
    label: t("portal.skills.deletePlatform"),
    danger: true,
    separator: true,
    disabled,
  });
  return list;
}

function onAdminSkillMenu(skill: SkillItem, id: string) {
  openMenuId.value = null;
  if (id === "overwrite") openOverwriteUpload(skill);
  else if (id === "revisions") openRevisions(skill);
  else if (id === "fork") void forkSkill(skill);
  else if (id === "download") void downloadSkill(skill);
  else if (id === "reset") void resetTemplate(skill);
  else if (id === "delete") openDelete(skill);
}

function handleDocClick(event: MouseEvent) {
  if (openMenuId.value === null) return;
  const target = event.target as HTMLElement;
  if (target.closest(".sk-menu-wrap")) return;
  openMenuId.value = null;
}

async function resetTemplate(skill: SkillItem) {
  openMenuId.value = null;
  busyId.value = skill.skill_id;
  busy.value = true;
  try {
    await resetSystemTemplateSkill(skill.skill_id, {
      includeDeleted: true,
    });
    flash(t("admin.skills.resetTemplateDone", { id: skill.skill_id }));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("admin.skills.resetTemplateFailed"), "err");
  } finally {
    busy.value = false;
    busyId.value = null;
  }
}

async function toggleEnabled(skill: SkillItem) {
  openMenuId.value = null;
  busyId.value = skill.skill_id;
  try {
    await setPlatformEnabled(skill.skill_id, !isPlatformEnabled(skill));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.toggleFailed"), "err");
  } finally {
    busyId.value = null;
  }
}

async function downloadSkill(skill: SkillItem) {
  openMenuId.value = null;
  busyId.value = skill.skill_id;
  try {
    await downloadPlatformPackage(skill.skill_id);
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.packageNotFound"), "err");
  } finally {
    busyId.value = null;
  }
}

function openDelete(skill: SkillItem) {
  openMenuId.value = null;
  deleteConfirm.value = "";
  deleteTarget.value = skill;
}

async function confirmDelete() {
  const skill = deleteTarget.value;
  if (!skill || deleteConfirm.value.trim() !== skill.skill_id) {
    flash(t("portal.skills.confirmIdMismatch"), "err");
    return;
  }
  busy.value = true;
  try {
    await deletePlatformSkill(skill.skill_id, deleteConfirm.value.trim(), {
      includeDeleted: true,
    });
    deleteTarget.value = null;
    flash(t("portal.skills.deleteSuccess"));
  } catch (exc) {
    flash(exc instanceof Error ? exc.message : t("portal.skills.deleteFailed"), "err");
  } finally {
    busy.value = false;
  }
}

function onUploaded(payload?: { unchanged?: boolean; version?: string; name?: string }) {
  const scope = uploadScope.value;
  const wasOverwrite = overwriteTarget.value != null;
  closeUpload();
  if (scope === "agent") {
    const label = payload?.name || "";
    flash(
      wasOverwrite
        ? t("admin.skills.agentUpdated", { name: label })
        : t("admin.skills.agentUploaded", { name: label }),
    );
    void loadAgentSkills();
    return;
  }
  if (payload?.unchanged) {
    flash(t("admin.skills.overwriteUnchanged"));
  } else if (wasOverwrite && payload?.version) {
    flash(t("admin.skills.overwriteUpdated", { version: payload.version }));
  } else {
    flash(t("portal.skills.installSuccess"));
  }
  void load();
}

onMounted(() => {
  void load();
  document.addEventListener("click", handleDocClick);
});

onUnmounted(() => {
  stopReviewPoll();
  document.removeEventListener("click", handleDocClick);
});
</script>

<style scoped>
.admin-skills {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
  width: 100%;
  max-width: 1120px;
  margin: 0 auto;
}

@media (max-width: 1320px) {
  .admin-skills {
    max-width: 920px;
  }
}

.pagehead {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.pagehead-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.pagehead h1 {
  margin: 0;
  font-size: var(--fs-24, 1.5rem);
  font-weight: 680;
  letter-spacing: var(--track-tighter, -0.03em);
}

.pagehead-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}

.section-switch {
  align-self: flex-start;
}

.sk-tab-count.is-alert {
  background: var(--warn-soft);
  color: var(--warn);
}

.skills-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.toolbar-search {
  flex: 1 1 260px;
  max-width: 380px;
}

.toolbar-filter {
  flex: 0 0 auto;
  min-width: 156px;
}

.wrap {
  margin-top: 16px;
}

.sk-admin-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}

.sk-reset-btn {
  height: 28px;
  padding: 0 12px;
  font-size: 12px;
}
.state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 56px 20px;
  border-radius: 20px;
  background: var(--surface-2);
  color: var(--muted);
  text-align: center;
  font-size: 13.5px;
}

.state.err {
  color: var(--err);
  background: var(--err-soft);
}

.delete-confirm-hint {
  margin: 0 0 10px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.45;
}

.review-loading-backdrop {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: grid;
  place-items: center;
  padding: 1rem;
  background: var(--atlas-overlay, rgb(0 0 0 / 45%));
  backdrop-filter: blur(4px);
}

.review-loading-card {
  margin: 0;
  padding: 0.85rem 1.25rem;
  border-radius: 16px;
  background: var(--overlay-bg, var(--bg));
  box-shadow: var(--shadow-lg);
  color: var(--ink);
  font-size: 0.875rem;
}

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}
</style>
