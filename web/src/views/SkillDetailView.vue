<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import SkillPackageFileTree from "@/components/common/SkillPackageFileTree.vue";
import CsvPreview from "@/components/preview/CsvPreview.vue";
import SkillEngagementStats from "@/components/SkillEngagementStats.vue";
import { renderMarkdown } from "@/composables/useMarkdownRender";
import { timeAgo } from "@/lib/formatTime";
import { previewKindFromPath } from "@/lib/previewKind";
import { publicName } from "@/lib/publicName";
import { skillUpdatedAbsolute } from "@/lib/skillUpdatedAt";
import { originFromForkedFrom } from "@/lib/skillFork";
import {
  type SkillDetail,
  type SkillEngagementScope,
  type SkillRequirement,
  type SkillVersionView,
  type UserSkillRevision,
  type UserSkillRevisionDiff,
  useSkills,
} from "@/composables/useSkills";

const router = useRouter();
const route = useRoute();

const {
  fetchDetail,
  fetchVersion,
  fetchUserSkillRevisions,
  fetchUserSkillRevisionDiff,
  rollbackUserSkillRevision,
  fetchCompanionContent,
  fork,
  forkCommunity,
  setUserEnabled,
  setCommunitySkillEnabled,
  setSkillStar,
} = useSkills();

const skill = ref<SkillDetail | null>(null);
const loading = ref(true);
const error = ref("");
const notice = ref("");
const selectedVersionView = ref<SkillVersionView | null>(null);
const versionViewTab = ref<"content" | "diff">("diff");
const versionLoading = ref(false);
const versionError = ref("");

const userRevisions = ref<UserSkillRevision[]>([]);
const revisionsLoading = ref(false);
const revisionsError = ref("");
const selectedRevisionId = ref<string | null>(null);
const selectedRevisionDiff = ref<UserSkillRevisionDiff | null>(null);
const revisionDiffLoading = ref(false);
const revisionDiffError = ref("");
const revisionPane = ref<"diff" | "content">("diff");
const confirmRollback = ref(false);
const rollingBack = ref(false);

type DetailTabId = "overview" | "files" | "versions";
const contentTab = ref<DetailTabId>("overview");

const selectedPath = ref<string | null>(null);
const companionContent = ref("");
const companionLoading = ref(false);
const companionError = ref("");
const forking = ref(false);
const toggleEnableBusy = ref(false);
const starBusy = ref(false);

const skillId = computed(() => {
  const id = route.params.id;
  return typeof id === "string" ? id : "";
});
const layerParam = computed(() => {
  const layer = route.query.layer;
  return typeof layer === "string" ? layer : undefined;
});
const fromAdmin = computed(() => route.query.from === "admin");
let pageActive = true;
onBeforeUnmount(() => {
  pageActive = false;
});

function requirementStatusTitle(req: SkillRequirement): string {
  if (req.available) return t("portal.skills.requiresAvailable");
  return req.optional
    ? t("portal.skills.requiresMissingOptional")
    : t("portal.skills.requiresMissingRequired");
}

const companionTreeFiles = computed(() =>
  (skill.value?.companions ?? []).map((item) => ({
    path: item.path,
    size: typeof item.size === "number" ? item.size : null,
    previewable: true,
  })),
);

async function reloadDetail(preferPath?: string | null) {
  skill.value = await fetchDetail(skillId.value, layerParam.value);
  const nextPath =
    preferPath &&
    skill.value.companions?.some((c) => c.path === preferPath)
      ? preferPath
      : selectedPath.value &&
          skill.value.companions?.some((c) => c.path === selectedPath.value)
        ? selectedPath.value
        : skill.value.companions?.[0]?.path ?? null;
  if (nextPath) {
    await openCompanion(nextPath);
  } else {
    selectedPath.value = null;
    companionContent.value = "";
    companionError.value = "";
  }
}

const engagementScope = computed<SkillEngagementScope | null>(() => {
  const layer = skill.value?.layer;
  if (layer === "community") return layer;
  return layer === "platform" ? layer : null;
});
const showEngagementStats = computed(() => engagementScope.value != null);
const canStarSkill = computed(() => {
  if (!skill.value || !engagementScope.value) return false;
  return !(skill.value.layer === "community" && skill.value.is_publisher);
});

async function load() {
  const id = skillId.value;
  if (!id || !pageActive) return;
  loading.value = true;
  error.value = "";
  notice.value = "";
  selectedVersionView.value = null;
  versionError.value = "";
  userRevisions.value = [];
  revisionsError.value = "";
  selectedRevisionId.value = null;
  selectedRevisionDiff.value = null;
  revisionDiffError.value = "";
  confirmRollback.value = false;
  contentTab.value = "overview";
  selectedPath.value = null;
  companionContent.value = "";
  companionError.value = "";
  try {
    if (!pageActive || skillId.value !== id) return;
    await reloadDetail(null);
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("common.error.load");
  } finally {
    if (pageActive && skillId.value === id) loading.value = false;
  }
}

const hasWholePackageRevisions = computed(
  () =>
    skill.value?.layer === "user" &&
    ((skill.value.revision_count ?? 0) > 0 || userRevisions.value.length > 0),
);

const hasVersionsTab = computed(
  () =>
    skill.value?.layer === "user" &&
    (hasWholePackageRevisions.value || Boolean(skill.value.versions?.length)),
);

const detailTabs = computed(() => {
  const tabs: Array<{ id: DetailTabId; icon: string; label: string; count?: number }> = [
    { id: "overview", icon: "i-eye", label: t("portal.skills.tabOverview") },
    {
      id: "files",
      icon: "i-folder",
      label: t("portal.skills.tabFiles"),
      count: skill.value?.companions?.length || undefined,
    },
  ];
  if (hasVersionsTab.value && skill.value) {
    const revCount =
      (skill.value.revision_count ?? 0) > 0
        ? skill.value.revision_count
        : userRevisions.value.length || skill.value.versions?.length;
    tabs.push({
      id: "versions",
      icon: "i-history",
      label: t("portal.skills.versionHistoryTitle"),
      count: revCount,
    });
  }
  return tabs;
});

function switchTab(tab: DetailTabId) {
  contentTab.value = tab;
  notice.value = "";
  if (tab === "files" && !selectedPath.value && skill.value?.companions?.[0]) {
    void openCompanion(skill.value.companions[0].path);
  }
  if (tab === "versions" && hasWholePackageRevisions.value) {
    void loadUserRevisions();
  }
}

async function openCompanion(path: string) {
  selectedPath.value = path;
  companionContent.value = "";
  companionError.value = "";
  companionLoading.value = true;
  try {
    const res = await fetchCompanionContent(
      skillId.value,
      path,
      layerParam.value,
    );
    companionContent.value = res.content;
  } catch (exc) {
    companionError.value =
      exc instanceof Error && exc.message
        ? exc.message
        : t("portal.skills.companionLoadFailed");
  } finally {
    companionLoading.value = false;
  }
}

function goBack() {
  if (fromAdmin.value) {
    router.push("/admin/skills");
    return;
  }
  router.push("/skills");
}

function viewPlatformOriginal() {
  const origin = originFromForkedFrom(skill.value?.forked_from);
  if (origin?.layer === "community") {
    router.push(`/skills/${encodeURIComponent(origin.skillId)}?layer=community`);
    return;
  }
  const id = origin?.skillId || skillId.value;
  router.push(`/skills/${encodeURIComponent(id)}?layer=platform`);
}

function viewUserVersion() {
  const copyId = skill.value?.user_fork_id || skillId.value;
  router.push(`/skills/${encodeURIComponent(copyId)}?layer=user`);
}

async function doFork() {
  forking.value = true;
  notice.value = "";
  try {
    const copied =
      skill.value?.layer === "community"
        ? await forkCommunity(skillId.value)
        : await fork(skillId.value);
    router.replace(`/skills/${encodeURIComponent(copied.skill_id)}?layer=user`);
    notice.value = t("portal.skills.saved");
  } catch (exc) {
    notice.value = exc instanceof Error ? exc.message : t("common.error.forkSkill");
  } finally {
    forking.value = false;
  }
}

const canToggleDirectEnable = computed(() => {
  if (!skill.value || fromAdmin.value) return false;
  if (skill.value.layer === "user" || skill.value.layer === "community") return true;
  if (
    skill.value.layer === "platform" &&
    (skill.value.global_enabled ?? true) !== false
  ) {
    return true;
  }
  return false;
});

const isDirectEnabled = computed(() => {
  if (!skill.value) return false;
  if (skill.value.layer === "community") return Boolean(skill.value.enabled);
  if (skill.value.layer === "user") return skill.value.enabled !== false;
  return (skill.value.user_enabled ?? skill.value.enabled) !== false;
});

async function toggleDirectEnable() {
  if (!skill.value || !canToggleDirectEnable.value) return;
  toggleEnableBusy.value = true;
  notice.value = "";
  try {
    const next = !isDirectEnabled.value;
    const label = skill.value.name || skill.value.skill_id;
    if (skill.value.layer === "community") {
      const res = await setCommunitySkillEnabled(skill.value.skill_id, next);
      skill.value.enabled = res.enabled;
      skill.value.user_enabled = res.enabled;
      skill.value.enabled_user_count = res.enabled_user_count;
      notice.value = res.enabled
        ? t("portal.skills.communityEnabledNotice", { id: label })
        : t("portal.skills.communityDisabledNotice", { id: label });
    } else if (skill.value.layer === "user") {
      await setUserEnabled(skill.value.skill_id, next, "user");
      skill.value.user_enabled = next;
      skill.value.enabled = next;
      notice.value = next
        ? t("portal.skills.userEnabledNotice", { id: label })
        : t("portal.skills.userDisabledNotice", { id: label });
    } else {
      await setUserEnabled(skill.value.skill_id, next, "platform");
      skill.value.user_enabled = next;
      skill.value.enabled = next && (skill.value.global_enabled ?? true) !== false;
      notice.value = next
        ? t("portal.skills.platformUserEnabledNotice", { id: label })
        : t("portal.skills.platformUserDisabledNotice", { id: label });
    }
  } catch (exc) {
    notice.value = exc instanceof Error ? exc.message : t("portal.skills.toggleFailed");
  } finally {
    toggleEnableBusy.value = false;
  }
}

async function toggleSkillStar() {
  if (!skill.value || !engagementScope.value || !canStarSkill.value) return;
  starBusy.value = true;
  notice.value = "";
  try {
    const result = await setSkillStar(
      engagementScope.value,
      skill.value.skill_id,
      !skill.value.starred,
    );
    skill.value.starred = result.starred;
    skill.value.star_count = result.star_count;
  } catch (exc) {
    notice.value =
      exc instanceof Error ? exc.message : t("portal.skills.communityStarFailed");
  } finally {
    starBusy.value = false;
  }
}

async function openHistoricalVersion(version: string) {
  versionLoading.value = true;
  versionError.value = "";
  try {
    selectedVersionView.value = await fetchVersion(skillId.value, version);
    versionViewTab.value = selectedVersionView.value.is_current ? "content" : "diff";
  } catch (exc) {
    selectedVersionView.value = null;
    versionError.value =
      exc instanceof Error && exc.message
        ? exc.message
        : t("portal.skills.versionLoadFailed");
  } finally {
    versionLoading.value = false;
  }
}

function revisionSourceLabel(source: string): string {
  switch (source) {
    case "skill_publish":
      return t("portal.skills.revisionSourcePublish");
    case "upload_zip":
      return t("portal.skills.revisionSourceUploadZip");
    case "upload_md":
      return t("portal.skills.revisionSourceUploadMd");
    case "fork":
      return t("portal.skills.revisionSourceFork");
    case "rollback":
      return t("portal.skills.revisionSourceRollback");
    default:
      return source;
  }
}

const hasRevisionCompanionChanges = computed(() => {
  const diff = selectedRevisionDiff.value;
  if (!diff) return false;
  return (
    diff.companions_added.length > 0 ||
    diff.companions_removed.length > 0 ||
    diff.companions_modified.length > 0
  );
});

async function loadUserRevisions(preferRevisionId?: string | null) {
  const id = skillId.value;
  if (!id || !pageActive) return;
  revisionsLoading.value = true;
  revisionsError.value = "";
  try {
    const res = await fetchUserSkillRevisions(id);
    if (!pageActive || skillId.value !== id) return;
    userRevisions.value = res.items;
    if (skill.value) {
      skill.value.revision_count = res.items.length;
    }
    const target =
      (preferRevisionId && res.items.find((r) => r.revision_id === preferRevisionId)) ||
      (selectedRevisionId.value &&
        res.items.find((r) => r.revision_id === selectedRevisionId.value)) ||
      res.items.find((r) => !r.is_current) ||
      res.items[0] ||
      null;
    if (target) {
      await selectUserRevision(target);
    } else {
      selectedRevisionId.value = null;
      selectedRevisionDiff.value = null;
    }
  } catch (exc) {
    if (!pageActive || skillId.value !== id) return;
    revisionsError.value =
      exc instanceof Error && exc.message
        ? exc.message
        : t("portal.skills.revisionsLoadFailed");
  } finally {
    if (pageActive && skillId.value === id) {
      revisionsLoading.value = false;
    }
  }
}

async function selectUserRevision(rev: UserSkillRevision) {
  const id = skillId.value;
  selectedRevisionId.value = rev.revision_id;
  confirmRollback.value = false;
  revisionDiffLoading.value = true;
  revisionDiffError.value = "";
  try {
    const diff = await fetchUserSkillRevisionDiff(id, rev.revision_id);
    if (!pageActive || skillId.value !== id || selectedRevisionId.value !== rev.revision_id) {
      return;
    }
    selectedRevisionDiff.value = diff;
    revisionPane.value = diff.revision.is_current ? "content" : "diff";
  } catch (exc) {
    if (!pageActive || skillId.value !== id || selectedRevisionId.value !== rev.revision_id) {
      return;
    }
    selectedRevisionDiff.value = null;
    revisionDiffError.value =
      exc instanceof Error && exc.message
        ? exc.message
        : t("portal.skills.revisionsLoadFailed");
  } finally {
    if (pageActive && skillId.value === id && selectedRevisionId.value === rev.revision_id) {
      revisionDiffLoading.value = false;
    }
  }
}

async function doUserRollback() {
  const id = skillId.value;
  const revId = selectedRevisionId.value;
  if (!id || !revId) return;
  rollingBack.value = true;
  revisionDiffError.value = "";
  notice.value = "";
  try {
    const res = await rollbackUserSkillRevision(id, revId);
    if (!pageActive || skillId.value !== id) return;
    confirmRollback.value = false;
    await reloadDetail(null);
    await loadUserRevisions(res.revision_id);
    notice.value = t("portal.skills.rollbackSuccess", {
      from: res.restored_from_version,
      to: res.skill.version,
    });
  } catch (exc) {
    if (!pageActive || skillId.value !== id) return;
    revisionDiffError.value =
      exc instanceof Error && exc.message ? exc.message : t("portal.skills.rollbackFailed");
  } finally {
    if (pageActive && skillId.value === id) {
      rollingBack.value = false;
    }
  }
}

const renderedOverview = computed(() => {
  const text = skill.value?.body;
  if (!text) return "";
  return renderMarkdown(text, { filePathChips: false });
});

const selectedIsMarkdown = computed(() =>
  previewKindFromPath(selectedPath.value) === "markdown",
);
const selectedIsCsv = computed(
  () => previewKindFromPath(selectedPath.value) === "csv",
);

const renderedCompanion = computed(() => {
  const text = companionContent.value;
  if (!text || !selectedIsMarkdown.value) return "";
  return renderMarkdown(text, { filePathChips: false });
});

// AppShell 用 mode="out-in"：路由先切走、本页仍在离场。缺 id 时再 load 会把
// loading 打成 true、拆掉整页 DOM，transitionend 丢失后出口一直空白。
watch(
  [skillId, layerParam],
  ([id]) => {
    if (!id) return;
    void load();
  },
  { immediate: true },
);
</script>

<template>
  <main class="main skill-detail-page">
    <header class="topbar detail-topbar">
      <div class="detail-topbar-inner">
        <div class="detail-topbar-left">
          <button type="button" class="btn ghost pill back-btn" @click="goBack">
            <AtlasIcon name="i-arrow-left" size="sm" />
            {{ t("portal.skills.backToList") }}
          </button>
          <div v-if="skill" class="topbar-meta">
            <span class="sk-layer-tag" :data-layer="skill.layer">
              {{
                skill.layer === "platform"
                  ? t("portal.skills.layerPlatform")
                  : skill.layer === "community"
                    ? t("portal.skills.layerCommunity")
                    : t("portal.skills.layerUser")
              }}
            </span>
            <span v-if="skill.layer === 'community'" class="topbar-meta-text">
              {{ t("portal.skills.publisher", { name: publicName(skill.publisher_nickname) }) }}
            </span>
            <span v-if="skillUpdatedAbsolute(skill.updated_at)" class="topbar-meta-text">
              {{ t("portal.skills.updatedAt", { time: skillUpdatedAbsolute(skill.updated_at) }) }}
            </span>
            <SkillEngagementStats
              :copies="showEngagementStats ? (skill.copy_count ?? 0) : undefined"
              :stars="showEngagementStats ? (skill.star_count ?? 0) : undefined"
              :starred="Boolean(skill.starred)"
            />
          </div>
        </div>
        <div class="detail-topbar-actions">
          <button
            v-if="canToggleDirectEnable"
            type="button"
            class="detail-switch"
            role="switch"
            :aria-checked="isDirectEnabled"
            :aria-label="isDirectEnabled ? t('common.disable') : t('common.enable')"
            :title="isDirectEnabled ? t('common.disable') : t('common.enable')"
            :disabled="toggleEnableBusy"
            @click="toggleDirectEnable"
          >
            <span class="detail-switch-label">
              {{ isDirectEnabled ? t("common.enabled") : t("common.disabled") }}
            </span>
            <span class="detail-switch-track" aria-hidden="true">
              <span class="detail-switch-thumb" />
            </span>
          </button>
          <button
            v-if="canStarSkill"
            type="button"
            class="btn pill"
            :class="{ primary: skill?.starred }"
            :disabled="starBusy"
            @click="toggleSkillStar"
          >
            <AtlasIcon name="i-star" size="sm" />
            {{
              skill?.starred
                ? t("portal.skills.communityUnstar")
                : t("portal.skills.communityStar")
            }}
          </button>
          <button
            v-if="
              skill?.layer === 'platform' ||
              (skill?.layer === 'community' && !skill.is_publisher)
            "
            type="button"
            class="btn pill"
            :disabled="forking || Boolean(skill?.forked)"
            @click="doFork"
          >
            <AtlasIcon name="i-copy" size="sm" />
            {{
              skill?.layer === "community" && skill.forked
                ? t("portal.skills.alreadyForked")
                : t("portal.skills.forkToMine")
            }}
          </button>
          <button
            v-if="skill?.layer === 'user' && skill?.forked_from"
            type="button"
            class="btn pill"
            @click="viewPlatformOriginal"
          >
            <AtlasIcon name="i-branch" size="sm" />
            {{ t("portal.skills.viewPlatformOriginal") }}
          </button>
          <button
            v-if="layerParam === 'platform' && skill?.user_fork_id"
            type="button"
            class="btn pill"
            @click="viewUserVersion"
          >
            <AtlasIcon name="i-arrow-left" size="sm" />
            {{ t("portal.skills.viewUserVersion") }}
          </button>
        </div>
      </div>
    </header>

    <div class="skill-shell">
      <div v-if="loading" class="loading-state">
        {{ t("common.loading") }}
      </div>

      <div v-else-if="error" class="error-state">
        {{ error }}
      </div>

      <div v-else-if="skill" class="skill-detail">
        <header class="skill-header">
          <h1>{{ skill.name }}</h1>
          <p v-if="skill.description" class="skill-desc">{{ skill.description }}</p>
          <div
            v-if="skill.forked_from || skill.tags?.length || skill.triggers.length"
            class="skill-meta-tags"
          >
            <span v-if="skill.forked_from" class="tag mono" :title="skill.forked_from">
              {{ t("portal.skills.forkedFrom", { source: skill.forked_from }) }}
            </span>
            <span v-for="tag in skill.tags" :key="`tag:${tag}`" class="tag">{{ tag }}</span>
            <span v-for="trigger in skill.triggers" :key="`trg:${trigger}`" class="trigger-tag">
              {{ trigger }}
            </span>
          </div>
          <div v-if="skill.requires?.length" class="requires-strip">
            <span class="requires-label">{{ t("portal.skills.requires") }}</span>
            <ul class="requires-list">
              <li
                v-for="req in skill.requires"
                :key="`${req.kind}:${req.slug}`"
                class="requires-item"
                :class="{ unavailable: !req.available, optional: req.optional }"
                :title="req.reason || requirementStatusTitle(req)"
              >
                <span class="requires-status" :title="requirementStatusTitle(req)">
                  {{ req.available ? "●" : "○" }}
                </span>
                <code class="requires-spec">{{ req.kind }}:{{ req.slug }}</code>
                <span v-if="req.resource_name" class="requires-name">{{ req.resource_name }}</span>
                <span v-if="req.optional" class="requires-badge">{{
                  t("portal.skills.requiresOptional")
                }}</span>
                <span v-if="!req.available" class="requires-badge missing">{{
                  t("portal.skills.requiresMissing")
                }}</span>
              </li>
            </ul>
          </div>
          <p v-if="skill.layer === 'community'" class="readonly-hint">
            {{ t("portal.skills.communityReadonlyHint") }}
          </p>
          <p v-if="notice" class="notice">{{ notice }}</p>
        </header>

        <div class="detail-tabs-row">
          <AtlasPillSwitch
            class="content-switch"
            :count="detailTabs.length"
            :index="Math.max(0, detailTabs.findIndex((tab) => tab.id === contentTab))"
            :label="t('portal.skills.detail')"
          >
            <button
              v-for="tab in detailTabs"
              :key="tab.id"
              type="button"
              role="tab"
              :class="{ active: contentTab === tab.id }"
              :aria-selected="contentTab === tab.id"
              @click="switchTab(tab.id)"
            >
              <AtlasIcon :name="tab.icon" size="sm" />
              {{ tab.label }}
              <span v-if="tab.count !== undefined" class="segmented-count">
                {{ tab.count }}
              </span>
            </button>
          </AtlasPillSwitch>
        </div>

        <div class="detail-stage">
          <section v-show="contentTab === 'overview'" class="panel stage-scroll">
            <div class="skill-body markdown-body" v-html="renderedOverview" />
          </section>

          <section v-show="contentTab === 'files'" class="files-panel">
            <div class="package-browser">
              <aside class="package-sidebar">
                <div class="package-sidebar-head">
                  <h2>{{ t("portal.skills.packageFiles") }}</h2>
                </div>
                <SkillPackageFileTree
                  :files="companionTreeFiles"
                  :selected-path="selectedPath"
                  :reset-key="skillId"
                  @select="openCompanion"
                />
              </aside>

              <section class="package-preview">
                <template v-if="selectedPath">
                  <header class="preview-head">
                    <div class="preview-titles">
                      <h2>{{ selectedPath }}</h2>
                    </div>
                  </header>
                  <div
                    class="preview-body"
                    :class="{ 'is-csv': selectedIsCsv }"
                  >
                    <p v-if="companionLoading" class="loading-state compact">{{ t("common.loading") }}</p>
                    <p v-else-if="companionError" class="error-state compact">{{ companionError }}</p>
                    <template v-else>
                      <div
                        v-if="selectedIsMarkdown"
                        class="skill-body markdown-body"
                        v-html="renderedCompanion"
                      />
                      <div v-else-if="selectedIsCsv" class="companion-csv">
                        <CsvPreview :path="selectedPath" :content="companionContent" />
                      </div>
                      <pre v-else class="companion-pre mono">{{ companionContent }}</pre>
                    </template>
                  </div>
                </template>
                <div v-else class="preview-empty">
                  {{ t("portal.skills.selectCompanionHint") }}
                </div>
              </section>
            </div>
          </section>

          <section
            v-if="hasVersionsTab"
            v-show="contentTab === 'versions'"
            class="panel stage-scroll versions-panel"
          >
            <template v-if="hasWholePackageRevisions">
              <div class="revisions-browser">
                <aside class="revisions-list">
                  <p v-if="revisionsLoading" class="loading-state compact">
                    {{ t("common.loading") }}
                  </p>
                  <p v-else-if="revisionsError" class="error-state compact">
                    {{ revisionsError }}
                  </p>
                  <p v-else-if="!userRevisions.length" class="revisions-empty">
                    {{ t("portal.skills.revisionsEmpty") }}
                  </p>
                  <button
                    v-for="rev in userRevisions"
                    :key="rev.revision_id"
                    type="button"
                    class="revision-row"
                    :class="{
                      active: selectedRevisionId === rev.revision_id,
                      current: rev.is_current,
                    }"
                    @click="selectUserRevision(rev)"
                  >
                    <div class="revision-row-top">
                      <span class="revision-ver mono">v{{ rev.version }}</span>
                      <span v-if="rev.is_current" class="revision-badge">
                        {{ t("portal.skills.currentVersion") }}
                      </span>
                      <span class="revision-source">
                        {{ revisionSourceLabel(rev.source) }}
                      </span>
                    </div>
                    <p v-if="rev.note" class="revision-note">{{ rev.note }}</p>
                    <div class="revision-row-meta">
                      <span>{{ timeAgo(rev.created_at) }}</span>
                      <span class="mono">{{ rev.package_digest.slice(0, 8) }}</span>
                    </div>
                  </button>
                </aside>

                <div class="revisions-detail">
                  <p v-if="!selectedRevisionId" class="revisions-empty">
                    {{ t("portal.skills.revisionsSelectHint") }}
                  </p>
                  <p v-else-if="revisionDiffLoading" class="loading-state compact">
                    {{ t("common.loading") }}
                  </p>
                  <p v-else-if="revisionDiffError" class="error-state compact">
                    {{ revisionDiffError }}
                  </p>
                  <template v-else-if="selectedRevisionDiff">
                    <header class="revision-detail-head">
                      <AtlasPillSwitch
                        class="version-switch"
                        :count="2"
                        :index="revisionPane === 'diff' ? 1 : 0"
                      >
                        <button
                          type="button"
                          role="tab"
                          :class="{ active: revisionPane === 'content' }"
                          :aria-selected="revisionPane === 'content'"
                          @click="revisionPane = 'content'"
                        >
                          {{ t("portal.skills.versionContent") }}
                        </button>
                        <button
                          type="button"
                          role="tab"
                          :class="{ active: revisionPane === 'diff' }"
                          :aria-selected="revisionPane === 'diff'"
                          :disabled="selectedRevisionDiff.revision.is_current"
                          @click="revisionPane = 'diff'"
                        >
                          {{ t("portal.skills.versionDiffVsCurrent") }}
                        </button>
                      </AtlasPillSwitch>
                      <button
                        v-if="!selectedRevisionDiff.revision.is_current"
                        type="button"
                        class="btn pill primary"
                        :disabled="rollingBack"
                        @click="confirmRollback = true"
                      >
                        <AtlasIcon name="i-refresh" size="sm" />
                        {{ t("portal.skills.rollbackAction") }}
                      </button>
                    </header>

                    <div v-if="confirmRollback" class="rollback-confirm-bar">
                      <span>
                        {{
                          t("portal.skills.rollbackConfirmHint", {
                            version: selectedRevisionDiff.revision.version,
                          })
                        }}
                      </span>
                      <span class="rollback-confirm-btns">
                        <button
                          type="button"
                          class="btn pill"
                          :disabled="rollingBack"
                          @click="confirmRollback = false"
                        >
                          {{ t("common.cancel") }}
                        </button>
                        <button
                          type="button"
                          class="btn pill danger"
                          :disabled="rollingBack"
                          @click="doUserRollback"
                        >
                          {{ t("portal.skills.rollbackConfirmButton") }}
                        </button>
                      </span>
                    </div>

                    <template v-if="revisionPane === 'diff'">
                      <p class="version-compare-hint">
                        {{
                          t("portal.skills.versionCompareHeading", {
                            from: selectedRevisionDiff.from_version,
                            to: selectedRevisionDiff.to_version,
                          })
                        }}
                      </p>

                      <div v-if="hasRevisionCompanionChanges" class="revision-companions">
                        <span class="revision-companions-label">
                          {{ t("portal.skills.companionChangesTitle") }}
                        </span>
                        <div class="revision-chips">
                          <span
                            v-for="p in selectedRevisionDiff.companions_added"
                            :key="`+${p}`"
                            class="revision-chip add mono"
                          >
                            + {{ p }}
                          </span>
                          <span
                            v-for="p in selectedRevisionDiff.companions_modified"
                            :key="`~${p}`"
                            class="revision-chip mod mono"
                          >
                            ~ {{ p }}
                          </span>
                          <span
                            v-for="p in selectedRevisionDiff.companions_removed"
                            :key="`-${p}`"
                            class="revision-chip rem mono"
                          >
                            - {{ p }}
                          </span>
                        </div>
                      </div>

                      <pre class="version-pre mono">{{
                        selectedRevisionDiff.diff_text || t("portal.skills.versionNoDiff")
                      }}</pre>

                      <div
                        v-if="selectedRevisionDiff.companion_diffs.length"
                        class="companion-diffs-stack"
                      >
                        <div
                          v-for="comp in selectedRevisionDiff.companion_diffs"
                          :key="comp.path"
                          class="companion-diff-block"
                        >
                          <div class="companion-diff-head">
                            <span class="mono">{{ comp.path }}</span>
                            <span v-if="comp.truncated" class="revision-chip mod">
                              {{ t("portal.skills.companionDiffTruncated") }}
                            </span>
                          </div>
                          <pre class="version-pre mono">{{ comp.diff_text }}</pre>
                        </div>
                      </div>
                    </template>

                    <pre v-else class="version-pre mono">{{
                      selectedRevisionDiff.from_content
                    }}</pre>
                  </template>
                </div>
              </div>
            </template>

            <template v-else-if="skill.versions?.length">
              <div class="versions-list">
                <button
                  v-for="ver in [...skill.versions].reverse()"
                  :key="ver"
                  type="button"
                  class="version-tag"
                  :class="{
                    current: ver === skill.version,
                    active: selectedVersionView?.version === ver,
                  }"
                  :disabled="versionLoading"
                  @click="openHistoricalVersion(ver)"
                >
                  v{{ ver }}
                  <template v-if="ver === skill.version">
                    · {{ t("portal.skills.currentVersion") }}
                  </template>
                </button>
              </div>
              <p v-if="versionError" class="error-state compact">{{ versionError }}</p>
              <p v-else-if="versionLoading" class="loading-state compact">
                {{ t("common.loading") }}
              </p>
              <div v-else-if="selectedVersionView" class="version-panel">
                <AtlasPillSwitch
                  class="version-switch"
                  :count="2"
                  :index="versionViewTab === 'diff' ? 1 : 0"
                >
                  <button
                    type="button"
                    role="tab"
                    :class="{ active: versionViewTab === 'content' }"
                    :aria-selected="versionViewTab === 'content'"
                    @click="versionViewTab = 'content'"
                  >
                    {{ t("portal.skills.versionContent") }}
                  </button>
                  <button
                    type="button"
                    role="tab"
                    :class="{ active: versionViewTab === 'diff' }"
                    :aria-selected="versionViewTab === 'diff'"
                    :disabled="selectedVersionView.is_current"
                    @click="versionViewTab = 'diff'"
                  >
                    {{ t("portal.skills.versionDiffVsCurrent") }}
                  </button>
                </AtlasPillSwitch>
                <p v-if="versionViewTab === 'diff'" class="version-compare-hint">
                  {{
                    t("portal.skills.versionCompareHeading", {
                      from: selectedVersionView.version,
                      to: selectedVersionView.current_version,
                    })
                  }}
                </p>
                <pre
                  v-if="versionViewTab === 'content'"
                  class="version-pre mono"
                >{{ selectedVersionView.content }}</pre>
                <pre
                  v-else
                  class="version-pre mono"
                >{{ selectedVersionView.diff_vs_current || t("portal.skills.versionNoDiff") }}</pre>
              </div>
            </template>
          </section>
        </div>
      </div>
    </div>
  </main>
</template>

<style scoped>
.skill-detail-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.topbar.detail-topbar {
  border-bottom: none;
  height: auto;
  flex: none;
  padding: 20px 28px 12px;
  justify-content: center;
}

.detail-topbar-inner {
  width: 100%;
  max-width: 1080px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.detail-topbar-left {
  display: inline-flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  min-width: 0;
}

.topbar-meta {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.topbar-meta-text {
  font-size: 12.5px;
  font-weight: 450;
  color: var(--muted-2, var(--muted));
  white-space: nowrap;
}

.detail-topbar-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: -10px;
}

.topbar .btn :deep(.ico.fill) {
  width: 14px;
  height: 14px;
}

.detail-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 0 4px;
  border: 0;
  border-radius: var(--r-pill, 999px);
  background: transparent;
  color: var(--muted, #6b7079);
  font: inherit;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  white-space: nowrap;
  flex: none;
}
.detail-switch:hover:not(:disabled) {
  color: var(--ink, #0b0c0e);
}
.detail-switch:disabled {
  opacity: 0.45;
  cursor: default;
}
.detail-switch:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}
.detail-switch-track {
  position: relative;
  display: block;
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: #c5c9d2;
  transition: background 0.18s ease;
}
:global([data-theme="dark"]) .detail-switch-track {
  background: #44474e;
}
.detail-switch[aria-checked="true"] .detail-switch-track {
  background: var(--blue, #2f5bea);
}
.detail-switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(11, 12, 14, 0.18);
  transition: transform 0.18s cubic-bezier(0.2, 0, 0, 1);
}
.detail-switch[aria-checked="true"] .detail-switch-thumb {
  transform: translateX(16px);
}

.skill-shell {
  flex: 1;
  min-height: 0;
  width: 100%;
  max-width: 1136px;
  margin: 0 auto;
  padding: 6px 28px 28px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-sizing: border-box;
}

.loading-state,
.error-state {
  padding: 40px;
  text-align: center;
  color: var(--muted, #6b7079);
}

.loading-state.compact,
.error-state.compact {
  padding: 12px 0;
  text-align: left;
}

.error-state {
  color: var(--err, #cf4034);
}

.skill-detail {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.skill-header {
  flex: none;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
}

.skill-header h1 {
  margin: 0;
  font-size: 26px;
  font-weight: 680;
  letter-spacing: -0.025em;
  line-height: 1.28;
  color: var(--ink);
}

.skill-desc {
  margin: 0;
  width: 100%;
  font-size: 14px;
  color: var(--muted);
  line-height: 1.65;
}

.sk-layer-tag {
  display: inline-flex;
  align-items: center;
  flex: none;
  padding: 2px 8px;
  border-radius: 6px;
  font-size: 11.5px;
  font-weight: 560;
  line-height: 1.35;
  letter-spacing: 0.01em;
}
.sk-layer-tag[data-layer="user"] {
  background: var(--ok-soft);
  color: var(--ok);
}
.sk-layer-tag[data-layer="platform"] {
  background: var(--blue-soft);
  color: var(--blue);
}
.sk-layer-tag[data-layer="community"] {
  background: color-mix(in srgb, var(--ai-polish-purple, #a855f7) 12%, var(--bg));
  color: color-mix(in srgb, var(--ai-polish-purple, #a855f7) 82%, var(--ink));
}
:global([data-theme="dark"]) .sk-layer-tag[data-layer="community"] {
  background: rgba(192, 132, 252, 0.16);
  color: var(--ai-polish-purple, #c084fc);
}

.skill-meta-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.requires-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12.5px;
}

.requires-label {
  color: var(--muted);
  font-weight: 560;
}

.readonly-hint {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}

.notice {
  margin: 0;
  font-size: 13px;
  color: var(--ok, #15915f);
}

.tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  background: var(--surface-2);
  border-radius: 6px;
  font-size: 11.5px;
  font-weight: 520;
  color: var(--muted);
}

.trigger-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  background: var(--surface-2);
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--ink-2, var(--muted));
}

.requires-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.requires-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
}

.requires-status {
  color: var(--ok, #15915f);
  font-size: 10px;
}

.requires-item.unavailable .requires-status {
  color: var(--warn, #b07908);
}

.requires-item.unavailable.optional .requires-status {
  color: var(--muted);
}

.requires-spec {
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--surface-2);
  font-size: 11.5px;
}

.requires-name {
  color: var(--muted);
}

.requires-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--surface-2);
  font-size: 11px;
  color: var(--muted);
}

.requires-badge.missing {
  background: var(--warn-soft);
  color: var(--warn);
}

.detail-tabs-row {
  flex: none;
  margin: 22px 0 16px;
}

.version-switch {
  margin-bottom: 10px;
}

.segmented-count {
  min-width: 1.25rem;
  padding: 0 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted-2, #9ba0a9) 22%, transparent);
  color: inherit;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  text-align: center;
}

.detail-stage {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.panel {
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--bg);
  padding: 26px 30px;
  box-shadow: 0 0 12px rgba(11, 12, 14, 0.04), 0 2px 6px rgba(11, 12, 14, 0.03);
}

.stage-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

.skill-body {
  overflow-x: auto;
}

:global([data-theme="dark"]) .panel,
:global([data-theme="dark"]) .package-sidebar,
:global([data-theme="dark"]) .package-preview {
  box-shadow: 0 0 14px rgba(0, 0, 0, 0.24), 0 2px 8px rgba(0, 0, 0, 0.28);
}

.files-panel {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.package-browser {
  flex: 1;
  min-height: 0;
  height: 100%;
  display: grid;
  grid-template-columns: minmax(230px, 268px) minmax(0, 1fr);
  gap: 16px;
  align-items: stretch;
}

.package-sidebar,
.package-preview {
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--bg);
  box-shadow: 0 0 12px rgba(11, 12, 14, 0.04), 0 2px 6px rgba(11, 12, 14, 0.03);
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.package-sidebar-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 16px 14px 6px;
}

.package-sidebar-head h2 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 620;
}

.preview-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 24px 6px;
}

.preview-titles h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--muted);
  word-break: break-all;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 10px 24px 26px;
}

.preview-body.is-csv {
  padding: 0;
  overflow: hidden;
  display: flex;
}

.companion-csv {
  flex: 1;
  min-width: 0;
  min-height: 0;
  width: 100%;
  display: flex;
}

.preview-empty {
  flex: 1;
  display: grid;
  place-items: center;
  padding: 40px 20px;
  color: var(--muted);
  font-size: 13px;
}

.companion-pre {
  margin: 0;
  padding: 0;
  background: transparent;
  border: 0;
  overflow: auto;
  font-size: 12.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.companions-empty {
  margin: 8px 4px 12px;
  color: var(--muted);
  font-size: 13px;
}

.versions-list {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.version-tag {
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--bg);
  color: var(--ink-2, var(--ink));
  font-size: 12px;
  cursor: pointer;
  transition: background 0.14s ease, border-color 0.14s ease;
}
.version-tag:hover {
  background: var(--surface-2);
}

.version-tag.current {
  border-color: var(--line-strong);
}

.version-tag.active {
  background: var(--surface-2);
  color: var(--ink);
  font-weight: 600;
}

.version-panel {
  margin-top: 14px;
}

.version-compare-hint {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--muted);
}

.version-pre {
  margin: 0;
  padding: 14px 16px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--surface, var(--surface-2));
  overflow: auto;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}

.revisions-browser {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  gap: 18px;
  min-height: 360px;
}

.revisions-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-right: 1px solid var(--line);
  padding-right: 14px;
  min-width: 0;
}

.revisions-empty {
  margin: 0;
  padding: 16px 8px;
  font-size: 13px;
  color: var(--muted);
}

.revision-row {
  text-align: left;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: transparent;
  color: inherit;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 5px;
  transition: background 0.14s ease, border-color 0.14s ease;
}

.revision-row:hover {
  background: var(--surface-2);
  border-color: var(--line-strong);
}

.revision-row.active {
  border-color: var(--accent, var(--blue, #2563eb));
  background: color-mix(in srgb, var(--accent, #2563eb) 8%, transparent);
}

.revision-row-top,
.revision-row-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  flex-wrap: wrap;
}

.revision-ver {
  font-size: 13px;
  font-weight: 600;
}

.revision-badge {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent, #2563eb) 14%, transparent);
  color: var(--accent, var(--ink));
  font-weight: 500;
}

.revision-source {
  font-size: 11px;
  color: var(--muted);
  margin-left: auto;
}

.revision-note {
  margin: 0;
  font-size: 12px;
  color: var(--ink-2, var(--ink));
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.revision-row-meta {
  font-size: 11px;
  color: var(--muted);
}

.revisions-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.revision-detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.rollback-confirm-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, var(--danger, #dc2626) 35%, var(--line));
  background: color-mix(in srgb, var(--danger, #dc2626) 8%, transparent);
  font-size: 12.5px;
  color: var(--ink);
}

.rollback-confirm-btns {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.btn.danger {
  border-color: var(--danger, #dc2626);
  background: var(--danger, #dc2626);
  color: #fff;
}

.revision-companions {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.revision-companions-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
}

.revision-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.revision-chip {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
}

.revision-chip.add {
  border-color: color-mix(in srgb, #16a34a 40%, var(--line));
  background: color-mix(in srgb, #16a34a 10%, transparent);
  color: #15803d;
}

.revision-chip.mod {
  border-color: color-mix(in srgb, #d97706 40%, var(--line));
  background: color-mix(in srgb, #d97706 10%, transparent);
  color: #b45309;
}

.revision-chip.rem {
  border-color: color-mix(in srgb, #dc2626 40%, var(--line));
  background: color-mix(in srgb, #dc2626 10%, transparent);
  color: #b91c1c;
}

.companion-diffs-stack {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.companion-diff-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.companion-diff-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2, var(--ink));
}

@media (max-width: 860px) {
  .revisions-browser {
    grid-template-columns: 1fr;
  }

  .revisions-list {
    border-right: 0;
    border-bottom: 1px solid var(--line);
    padding-right: 0;
    padding-bottom: 12px;
  }
  .skill-detail-page {
    height: auto;
    overflow: visible;
  }

  .topbar.detail-topbar {
    padding: 14px 16px 8px;
  }

  .skill-shell {
    overflow: visible;
    padding: 6px 16px 32px;
  }

  .panel {
    padding: 18px 18px;
  }

  .stage-scroll {
    overflow: visible;
  }

  .package-browser {
    grid-template-columns: 1fr;
    height: auto;
  }

  .package-sidebar {
    max-height: 280px;
  }

  .preview-head {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
