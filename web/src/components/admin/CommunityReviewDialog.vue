<template>
  <Teleport to="body">
    <div class="community-review" :data-verdict="verdictTone">
      <BaseDialog
        :open="true"
        :title="request.skill_name || request.skill_id"
        :description="headerMeta"
        :status="tEnum('enums.communityPublishStatus', request.status)"
        :status-tone="statusTone"
        :dismissible="!busy"
        size="xl"
        fill
        @close="emit('close')"
      >
        <template v-if="canDecide" #header-extra>
          <button
            type="button"
            class="header-rerun-btn"
            :disabled="busy"
            @click="emit('rerun')"
          >
            <AtlasIcon name="i-refresh" size="sm" />
            <span>{{ t("admin.skills.rerunReviewShort") }}</span>
          </button>
        </template>

        <div class="review-shell">
          <nav class="review-tabs" role="tablist">
            <button
              v-for="tab in tabs"
              :id="`review-tab-${tab.id}`"
              :key="tab.id"
              type="button"
              class="review-tab"
              role="tab"
              :class="{ active: pane === tab.id }"
              :aria-selected="pane === tab.id"
              :aria-controls="`review-panel-${tab.id}`"
              @click="pane = tab.id"
            >
              {{ tab.label }}
              <span
                v-if="tab.count != null"
                class="review-tab-count"
                :data-tone="tab.tone || 'default'"
              >
                {{ tab.count }}
              </span>
            </button>
          </nav>

          <div
            :id="`review-panel-${pane}`"
            class="review-body"
            role="tabpanel"
            :aria-labelledby="`review-tab-${pane}`"
          >
            <!-- Tab 1: Unified Overview (Signal Strip + Security Findings + AI Review) -->
            <div v-if="pane === 'overview'" class="review-scroll">
              <div v-if="request.snapshot_error" class="alert-banner" role="alert">
                <span class="alert-dot" aria-hidden="true" />
                <span>{{ snapshotErrorText }}</span>
              </div>

              <!-- 4-Column Inset Signal Strip (mirrors AdminUserDetailDialog meta-card) -->
              <section class="signal-strip">
                <div class="signal-item">
                  <span class="signal-label">{{ t("admin.skills.signalAiVerdict") }}</span>
                  <div class="signal-value" :data-tone="verdictTone">
                    <span
                      class="status-dot"
                      :class="{ 'is-pulse': isReviewInProgress }"
                      aria-hidden="true"
                    />
                    <span>{{ verdictLabel }}</span>
                  </div>
                  <span v-if="request.review_model" class="signal-sub mono" :title="request.review_model">
                    {{ request.review_model }}
                  </span>
                </div>

                <div class="signal-item">
                  <span class="signal-label">{{ t("admin.skills.reviewTabSecurity") }}</span>
                  <div class="signal-value" :data-tone="securityTone">
                    <span class="status-dot" aria-hidden="true" />
                    <span>{{ securitySummaryLabel }}</span>
                  </div>
                  <span v-if="scannerVersionsText" class="signal-sub mono" :title="scannerVersionsText">
                    {{ scannerVersionsText }}
                  </span>
                </div>

                <button
                  type="button"
                  class="signal-item signal-item--clickable"
                  @click="pane = 'files'"
                >
                  <span class="signal-label">{{ t("admin.skills.securityFiles") }}</span>
                  <span class="signal-value tabular">
                    <span>{{ filesMetricLabel }}</span>
                    <span v-if="unanalyzedFiles.length" class="mini-pill">
                      {{ t("admin.skills.nonTextBadge", { n: unanalyzedFiles.length }) }}
                    </span>
                  </span>
                  <span class="signal-sub">{{ t("admin.skills.inspectFilesLink") }}</span>
                </button>

                <div class="signal-item">
                  <span class="signal-label">{{ t("admin.skills.snapshotDigest") }}</span>
                  <div class="signal-value">
                    <code class="digest-code" :title="request.package_digest || ''">
                      {{ shortDigest(request.package_digest, 12) }}
                    </code>
                    <button
                      v-if="request.package_digest"
                      type="button"
                      class="copy-btn"
                      :title="t('common.copy')"
                      @click="copyDigest"
                    >
                      <AtlasIcon :name="digestCopied ? 'i-check' : 'i-copy'" size="sm" />
                    </button>
                  </div>
                  <span class="signal-sub mono" :title="request.skill_id">
                    {{ request.skill_id }}
                  </span>
                </div>
              </section>

              <!-- Structured Security Findings (only when present) -->
              <section
                v-if="securityFindings.length || unanalyzedFiles.length"
                class="overview-section"
              >
                <header class="section-head">
                  <h4>{{ t("admin.skills.securityFindings") }}</h4>
                  <span v-if="securityFindings.length" class="section-count">
                    {{ securityFindings.length }}
                  </span>
                </header>

                <div v-if="securityFindings.length" class="finding-inset">
                  <article
                    v-for="finding in securityFindings"
                    :key="`${finding.rule_id}:${finding.file}:${finding.line_start}`"
                    class="finding-row"
                    :data-severity="finding.severity"
                  >
                    <div class="finding-top">
                      <span class="sev-dot" :data-severity="finding.severity" aria-hidden="true" />
                      <code class="rule-pill">{{ finding.rule_id }}</code>
                      <button
                        v-if="finding.file && canJumpToFile(finding.file)"
                        type="button"
                        class="finding-loc-btn mono"
                        @click="jumpToFile(finding.file)"
                      >
                        {{ findingLocation(finding) }}
                      </button>
                      <span v-else class="finding-loc mono">{{ findingLocation(finding) }}</span>
                    </div>
                    <p class="finding-evidence">{{ finding.evidence_redacted }}</p>
                    <p class="finding-remediation">{{ finding.remediation }}</p>
                  </article>
                </div>

                <details v-if="unanalyzedFiles.length" class="unanalyzed-drawer">
                  <summary>
                    <span>{{ t("admin.skills.securityUnanalyzed") }}</span>
                    <span class="section-count">{{ unanalyzedFiles.length }}</span>
                  </summary>
                  <ul>
                    <li v-for="file in unanalyzedFiles" :key="file.path">
                      <code class="mono">{{ file.path }}</code>
                      <span v-if="formatSize(file.size)" class="muted-sep">
                        {{ formatSize(file.size) }}
                      </span>
                      <span class="muted-sep">{{ file.reason }}</span>
                    </li>
                  </ul>
                </details>
              </section>

              <!-- AI Semantic Review Body -->
              <section class="overview-section">
                <header class="section-head">
                  <h4>{{ t("admin.skills.aiReviewSection") }}</h4>
                </header>
                <div v-if="isReviewInProgress" class="review-pending-box">
                  <span class="status-dot is-pulse" aria-hidden="true" />
                  <span>{{ t("admin.skills.securityPending") }}</span>
                </div>
                <div v-else-if="semanticMarkdown" class="markdown-wrap inset-prose">
                  <MarkdownMessage :content="semanticMarkdown" :interactive="false" />
                </div>
                <p v-else class="review-empty">
                  {{
                    securityReport
                      ? t("admin.skills.securityNoFindings")
                      : t("admin.skills.securityPending")
                  }}
                </p>
              </section>
            </div>

            <!-- Tab 2: SKILL.md -->
            <div v-if="pane === 'skill'" class="review-scroll markdown-wrap">
              <MarkdownMessage
                v-if="request.skill_content"
                :content="skillMarkdown"
                :interactive="false"
              />
              <p v-else class="review-empty">{{ t("portal.skills.noContent") }}</p>
            </div>

            <!-- Tab 3: Diff vs live (updates only) -->
            <div v-if="pane === 'diff'" class="review-scroll">
              <template v-if="request.diff_vs_live">
                <div class="diff-head">
                  <span class="diff-ver-pill mono">
                    v{{ request.diff_vs_live.from_version || "—" }} → v{{
                      request.diff_vs_live.to_version || request.skill_version
                    }}
                  </span>
                  <div
                    v-if="
                      request.diff_vs_live.companions_added.length ||
                      request.diff_vs_live.companions_modified.length ||
                      request.diff_vs_live.companions_removed.length
                    "
                    class="diff-companion-chips"
                  >
                    <span
                      v-for="p in request.diff_vs_live.companions_added"
                      :key="`+${p}`"
                      class="diff-chip is-add mono"
                    >
                      + {{ p }}
                    </span>
                    <span
                      v-for="p in request.diff_vs_live.companions_modified"
                      :key="`~${p}`"
                      class="diff-chip is-mod mono"
                    >
                      ~ {{ p }}
                    </span>
                    <span
                      v-for="p in request.diff_vs_live.companions_removed"
                      :key="`-${p}`"
                      class="diff-chip is-del mono"
                    >
                      - {{ p }}
                    </span>
                  </div>
                </div>
                <pre class="manifest-pre mono">{{
                  request.diff_vs_live.diff_text || t("portal.skills.versionNoDiff")
                }}</pre>
              </template>
              <p v-else class="review-empty">{{ t("portal.skills.versionNoDiff") }}</p>
            </div>

            <!-- Tab 4: Unified Package File Inspector (reuses SkillPackageFileTree) -->
            <div v-if="pane === 'files'" class="review-files-wrap">
              <div class="files-bar">
                <span class="files-bar-count tabular">
                  {{ t("admin.skills.packageFileCount", { n: fileList.length }) }}
                </span>
                <span v-if="request.package_digest" class="files-bar-digest mono">
                  SHA256 {{ shortDigest(request.package_digest, 16) }}
                </span>
              </div>
              <div class="review-files">
                <aside class="file-side">
                  <SkillPackageFileTree
                    :files="fileList"
                    :selected-path="selectedPath"
                    :flagged-paths="findingFiles"
                    :reset-key="request.request_id"
                    :search-placeholder="t('admin.skills.filterFilesPlaceholder')"
                    @select="selectFile"
                  />
                </aside>
                <section class="file-preview">
                  <template v-if="selectedPath">
                    <header class="preview-head">
                      <h4 class="mono">{{ selectedPath }}</h4>
                    </header>
                    <div class="preview-body" :class="{ 'is-csv': selectedIsCsv }">
                      <p v-if="companionLoading" class="review-empty">{{ t("common.loading") }}</p>
                      <p v-else-if="companionError" class="review-empty err">
                        {{ companionError }}
                      </p>
                      <MarkdownMessage
                        v-else-if="selectedIsMarkdown"
                        :content="companionMarkdown"
                        :interactive="false"
                      />
                      <div v-else-if="selectedIsCsv" class="companion-csv">
                        <CsvPreview :path="selectedPath" :content="companionContent" />
                      </div>
                      <pre v-else class="companion-pre mono">{{ companionContent }}</pre>
                    </div>
                  </template>
                  <p v-else class="review-empty preview-empty">
                    {{ t("portal.skills.selectCompanionHint") }}
                  </p>
                </section>
              </div>
            </div>
          </div>
        </div>

        <template #footer>
          <div v-if="canDecide" class="decision-bar">
            <input
              :value="comment"
              type="text"
              class="decision-input"
              :class="{ 'needs-rationale': approvalNeedsComment && !comment.trim() }"
              :placeholder="commentPlaceholder"
              :disabled="busy"
              @input="onComment"
            />
            <div class="decision-actions">
              <button
                type="button"
                class="atlas-btn"
                :disabled="busy"
                @click="emit('close')"
              >
                {{ t("common.cancel") }}
              </button>
              <button
                type="button"
                class="atlas-btn atlas-btn-danger"
                :disabled="busy"
                @click="emit('reject')"
              >
                {{ t("admin.skills.rejectCommunity") }}
              </button>
              <button
                type="button"
                class="atlas-btn atlas-btn-primary"
                :disabled="approveDisabled"
                @click="emit('approve')"
              >
                {{ t("admin.skills.approveCommunity") }}
              </button>
            </div>
          </div>
          <div v-else class="decided-bar">
            <p class="decided-comment" :class="{ muted: !request.admin_comment }">
              {{ request.admin_comment || t("admin.skills.reviewCommentEmpty") }}
            </p>
            <button
              type="button"
              class="atlas-btn atlas-btn-primary"
              @click="emit('close')"
            >
              {{ t("common.close") }}
            </button>
          </div>
        </template>
      </BaseDialog>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import SkillPackageFileTree from "@/components/common/SkillPackageFileTree.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import CsvPreview from "@/components/preview/CsvPreview.vue";
import {
  type CommunityPublishRequest,
  type CommunitySecurityFinding,
  useSkills,
} from "@/composables/useSkills";
import { t, tEnum } from "@/i18n";
import {
  extractSemanticReviewMarkdown,
  formatSkillActor,
  shortDigest,
} from "@/lib/communityReviewSummary";
import { asCommunitySecurityReport } from "@/lib/communitySecurityReport";
import { timeAgo } from "@/lib/formatTime";
import { previewMarkdownWithFrontmatter } from "@/lib/markdownFrontmatter";
import { previewKindFromPath } from "@/lib/previewKind";
import { formatSkillFileSize } from "@/lib/skillFileTree";

const props = defineProps<{
  request: CommunityPublishRequest;
  comment: string;
  busy: boolean;
}>();

const emit = defineEmits<{
  close: [];
  approve: [];
  reject: [];
  rerun: [];
  "update:comment": [value: string];
}>();

const { fetchAdminCommunityCompanionContent } = useSkills();

type ReviewPane = "overview" | "skill" | "diff" | "files";
const pane = ref<ReviewPane>("overview");
const selectedPath = ref<string | null>(null);
const companionContent = ref("");
const companionLoading = ref(false);
const companionError = ref("");
const digestCopied = ref(false);

const companions = computed(() => props.request.companions ?? []);
const securityReport = computed(() => asCommunitySecurityReport(props.request.security_report));
const securityFindings = computed(() => securityReport.value?.findings ?? []);
const unanalyzedFiles = computed(() => securityReport.value?.unanalyzed_files ?? []);

const findingFiles = computed(() => {
  const set = new Set<string>();
  for (const item of securityFindings.value) {
    if (item.file) set.add(item.file);
  }
  return set;
});

const fileList = computed(() => {
  if (companions.value.length > 0) {
    return companions.value.map((c) => ({
      path: c.path,
      size: c.size ?? null,
      previewable: true,
    }));
  }
  return (props.request.manifest ?? [])
    .filter((entry) => entry.path !== "SKILL.md")
    .map((entry) => ({
      path: entry.path,
      size: entry.size ?? null,
      previewable: false,
    }));
});

const scannerVersionsText = computed(() =>
  Object.entries(props.request.scanner_versions ?? {})
    .map(([id, version]) => `${id}@${version}`)
    .join(" · "),
);

const isReviewInProgress = computed(
  () =>
    props.request.status === "submitted" &&
    (Boolean(props.request.review_in_progress) ||
      (props.request.reviewed_at === null &&
        props.request.verdict === "unavailable" &&
        !securityReport.value)),
);

const verdictTone = computed(() => {
  if (isReviewInProgress.value) return "info";
  if (props.request.verdict === "ok") return "ok";
  if (props.request.verdict === "warn" || props.request.verdict === "unavailable") return "warn";
  return "danger";
});

const verdictLabel = computed(() =>
  isReviewInProgress.value
    ? t("admin.skills.reviewInProgress")
    : tEnum("enums.communityReviewVerdict", props.request.verdict),
);

const securityTone = computed(() => {
  if (!securityReport.value) return isReviewInProgress.value ? "info" : "warn";
  const v = securityReport.value.policy_verdict;
  if (v === "ok") return "ok";
  if (v === "warn" || v === "unavailable") return "warn";
  return "danger";
});

const blockerFindingCount = computed(
  () =>
    securityFindings.value.filter(
      (item) => item.severity === "critical" && item.confidence === "high",
    ).length,
);

const securitySummaryLabel = computed(() => {
  if (!securityReport.value) {
    return isReviewInProgress.value
      ? t("admin.skills.reviewInProgress")
      : t("admin.skills.securityPendingShort");
  }
  const v = securityReport.value.policy_verdict;
  if (v === "blocker") {
    const count = blockerFindingCount.value || securityFindings.value.length;
    return t("admin.skills.securityBlockerCount", { n: count });
  }
  if (v === "ok") return t("admin.skills.securityClean");
  if (securityFindings.value.length > 0) {
    return t("admin.skills.securityWarnCount", { n: securityFindings.value.length });
  }
  return tEnum("enums.communityReviewVerdict", v);
});

const filesMetricLabel = computed(() => {
  if (securityReport.value) {
    const { files_analyzed, files_total } = securityReport.value.summary;
    return `${files_analyzed} / ${files_total}`;
  }
  const count = props.request.manifest?.length ?? companions.value.length + 1;
  return `${count}`;
});

const headerMeta = computed(() => {
  const parts = [
    `v${props.request.skill_version || "—"}`,
    formatSkillActor(props.request),
  ];
  if (props.request.updated_at) {
    parts.push(timeAgo(props.request.updated_at));
  }
  return parts.join(" · ");
});

const tabs = computed(() => [
  {
    id: "overview" as const,
    label: t("admin.skills.reviewTabOverview"),
    count: securityFindings.value.length > 0 ? securityFindings.value.length : null,
    tone: securityFindings.value.length > 0 ? securityTone.value : undefined,
  },
  { id: "skill" as const, label: t("admin.skills.reviewTabSkill") },
  ...(props.request.diff_vs_live
    ? [{ id: "diff" as const, label: t("admin.skills.reviewTabDiff") }]
    : []),
  {
    id: "files" as const,
    label: t("admin.skills.reviewTabFiles"),
    count: fileList.value.length,
  },
]);

const canDecide = computed(() => props.request.status === "submitted");

const statusTone = computed(() => {
  if (props.request.status === "approved") return "accent";
  if (props.request.status === "rejected") return "danger";
  if (verdictTone.value === "danger") return "danger";
  return "default";
});

const snapshotErrorText = computed(() =>
  canDecide.value
    ? `${t("admin.skills.snapshotUnavailable")} · ${props.request.snapshot_error}`
    : t("admin.skills.snapshotUnavailableHistory"),
);

const approvalNeedsComment = computed(
  () =>
    props.request.verdict === "blocker" ||
    props.request.verdict === "unavailable" ||
    isReviewInProgress.value,
);

const approveDisabled = computed(
  () =>
    props.busy ||
    Boolean(props.request.snapshot_error) ||
    (approvalNeedsComment.value && !props.comment.trim()),
);

const commentPlaceholder = computed(() => {
  if (isReviewInProgress.value) return t("admin.skills.reviewInProgressPlaceholder");
  if (approvalNeedsComment.value) return t("admin.skills.reviewRationaleRequiredPlaceholder");
  return t("admin.skills.reviewCommentPlaceholder");
});

const semanticMarkdown = computed(() =>
  extractSemanticReviewMarkdown(props.request.report_md, Boolean(securityReport.value)),
);

const selectedIsMarkdown = computed(
  () => previewKindFromPath(selectedPath.value) === "markdown",
);
const selectedIsCsv = computed(() => previewKindFromPath(selectedPath.value) === "csv");
const skillMarkdown = computed(() =>
  previewMarkdownWithFrontmatter(props.request.skill_content || ""),
);
const companionMarkdown = computed(() => previewMarkdownWithFrontmatter(companionContent.value));

function formatSize(bytes: number | null | undefined): string {
  return formatSkillFileSize(bytes);
}

function findingLocation(finding: CommunitySecurityFinding): string {
  if (!finding.file) return t("admin.skills.securityPackageLocation");
  return `${finding.file}:${finding.line_start}`;
}

function canJumpToFile(path: string): boolean {
  if (path === "SKILL.md") return true;
  return companions.value.some((c) => c.path === path);
}

function jumpToFile(path: string) {
  if (path === "SKILL.md") {
    pane.value = "skill";
    return;
  }
  pane.value = "files";
  void selectFile(path);
}

function onComment(event: Event) {
  emit("update:comment", (event.target as HTMLInputElement).value);
}

async function copyDigest() {
  if (!props.request.package_digest) return;
  try {
    await navigator.clipboard?.writeText(props.request.package_digest);
    digestCopied.value = true;
    window.setTimeout(() => {
      digestCopied.value = false;
    }, 1500);
  } catch {
    // clipboard unavailable in non-secure context
  }
}

async function selectFile(path: string) {
  selectedPath.value = path;
  companionLoading.value = true;
  companionError.value = "";
  companionContent.value = "";
  try {
    const data = await fetchAdminCommunityCompanionContent(props.request.request_id, path);
    companionContent.value = data.content;
  } catch (exc) {
    companionError.value =
      exc instanceof Error ? exc.message : t("portal.skills.companionLoadFailed");
  } finally {
    companionLoading.value = false;
  }
}

watch(
  () => props.request.request_id,
  () => {
    pane.value = "overview";
    selectedPath.value = null;
    companionContent.value = "";
    companionError.value = "";
  },
);
</script>

<style scoped>
.community-review :deep(section.dialog.dialog-xl) {
  width: min(100%, 66rem);
  height: min(86vh, 52rem);
  border-radius: 20px;
  padding: 20px 22px 16px;
}

.community-review :deep(section.dialog header) {
  margin-bottom: 12px;
}

.community-review :deep(section.dialog .dialog-body) {
  flex: 1;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.community-review :deep(section.dialog footer) {
  display: block;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.community-review :deep(.title-row h3) {
  flex: 0 1 auto;
  font-size: 17px;
  font-weight: 650;
  letter-spacing: -0.02em;
}

.community-review :deep(.dialog-status) {
  padding: 2px 9px;
  border-radius: var(--r-pill, 999px);
  font-size: 12px;
  font-weight: 550;
  background: var(--surface-2);
  color: var(--ink-2);
}

.community-review[data-verdict="ok"] :deep(.dialog-status) {
  color: var(--ok);
  background: var(--ok-soft);
}

.community-review[data-verdict="warn"] :deep(.dialog-status) {
  color: var(--warn);
  background: var(--warn-soft);
}

.community-review[data-verdict="danger"] :deep(.dialog-status) {
  color: var(--err);
  background: var(--err-soft);
}

.community-review[data-verdict="info"] :deep(.dialog-status) {
  color: var(--blue);
  background: var(--blue-soft);
}

.header-rerun-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 11px;
  margin-right: 4px;
  border: 0;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--ink-2);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background 140ms ease,
    color 140ms ease,
    transform 120ms ease-out;
}

.header-rerun-btn:hover:not(:disabled) {
  background: var(--surface-3);
  color: var(--ink);
}

.header-rerun-btn:active:not(:disabled) {
  transform: scale(0.97);
}

.header-rerun-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.review-shell {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  flex: 1;
}

.review-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  flex-shrink: 0;
  border-bottom: 1px solid var(--line);
}

.review-tab {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-bottom: -1px;
  padding: 8px 12px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13.5px;
  font-weight: 500;
  cursor: pointer;
  transition: color 140ms ease;
}

.review-tab:hover {
  color: var(--ink);
}

.review-tab.active {
  color: var(--ink);
  font-weight: 600;
  border-bottom-color: var(--blue);
}

.review-tab-count {
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  padding: 1px 6px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--muted);
}

.review-tab-count[data-tone="warn"] {
  background: var(--warn-soft);
  color: var(--warn);
}

.review-tab-count[data-tone="danger"] {
  background: var(--err-soft);
  color: var(--err);
}

.review-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.review-scroll {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px 2px 6px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.review-scroll > * {
  flex-shrink: 0;
}

.alert-banner {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
  line-height: 1.45;
}

.alert-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--err);
  flex: none;
}

/* 4-column inset summary strip — aligns directly with AdminUserDetailDialog */
.signal-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1px;
  margin: 0;
  border-radius: 14px;
  background: var(--line);
  overflow: hidden;
}

.signal-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  background: var(--surface-2);
  min-width: 0;
  text-align: left;
  border: 0;
  font: inherit;
}

.signal-item--clickable {
  cursor: pointer;
  transition: background 140ms ease;
}

.signal-item--clickable:hover {
  background: var(--surface-3);
}

.signal-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--muted);
}

.signal-value {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
  min-width: 0;
}

.signal-value[data-tone="ok"] .status-dot {
  background: var(--ok);
}
.signal-value[data-tone="warn"] .status-dot {
  background: var(--warn);
}
.signal-value[data-tone="danger"] {
  color: var(--err);
}
.signal-value[data-tone="danger"] .status-dot {
  background: var(--err);
}
.signal-value[data-tone="info"] .status-dot {
  background: var(--blue);
}

.signal-sub {
  margin: 0;
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
  background: var(--muted);
}

.status-dot.is-pulse {
  animation: dot-pulse 1.5s ease-in-out infinite;
}

@keyframes dot-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}

.mini-pill {
  padding: 1px 7px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-3);
  color: var(--muted);
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}

.digest-code {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
}

.copy-btn {
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  flex: none;
}

.copy-btn:hover {
  background: var(--surface-3);
  color: var(--ink);
}

.overview-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-head {
  display: flex;
  align-items: center;
  gap: 7px;
}

.section-head h4 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-2);
}

.section-count {
  padding: 1px 7px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.finding-inset {
  border-radius: 14px;
  background: var(--surface-2);
  overflow: hidden;
}

.finding-row {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.finding-row + .finding-row {
  border-top: 1px solid var(--line);
}

.finding-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.sev-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--muted);
  flex: none;
}

.sev-dot[data-severity="critical"],
.sev-dot[data-severity="high"] {
  background: var(--err);
}

.sev-dot[data-severity="medium"] {
  background: var(--warn);
}

.rule-pill {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink);
  padding: 1px 7px;
  border-radius: 6px;
  background: var(--bg);
}

.finding-loc-btn {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--blue);
  font-size: 12px;
  cursor: pointer;
  text-decoration: none;
}

.finding-loc-btn:hover {
  text-decoration: underline;
}

.finding-loc {
  font-size: 12px;
  color: var(--muted);
}

.finding-evidence {
  margin: 2px 0 0;
  font-size: 13px;
  color: var(--ink);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.finding-remediation {
  margin: 0;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.45;
}

.unanalyzed-drawer {
  border-radius: 12px;
  background: var(--surface-2);
  padding: 10px 14px;
  font-size: 13px;
}

.unanalyzed-drawer summary {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-weight: 500;
  color: var(--ink-2);
  list-style: none;
}

.unanalyzed-drawer summary::-webkit-details-marker {
  display: none;
}

.unanalyzed-drawer ul {
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 180px;
  overflow: auto;
}

.unanalyzed-drawer li {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--ink-2);
}

.muted-sep {
  color: var(--muted);
}

.review-pending-box {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 16px;
  border-radius: 14px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 13.5px;
}

.inset-prose {
  padding: 16px 18px;
  border-radius: 14px;
  background: var(--surface-2);
}

.markdown-wrap :deep(.markdown-body) {
  max-width: 100%;
  font-size: 13.5px;
}

.markdown-wrap :deep(.markdown-body table) {
  width: 100%;
  border-collapse: collapse;
}

.markdown-wrap :deep(.markdown-body th),
.markdown-wrap :deep(.markdown-body td) {
  vertical-align: top;
}

.markdown-wrap :deep(.markdown-body td code) {
  overflow-wrap: anywhere;
  word-break: break-word;
}

.review-empty {
  margin: 12px 0;
  color: var(--muted);
  font-size: 13.5px;
}

.review-empty.err {
  color: var(--err);
}

/* Diff tab */
.diff-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.diff-ver-pill {
  align-self: flex-start;
  padding: 3px 10px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 550;
}

.diff-companion-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.diff-chip {
  font-size: 12px;
  padding: 2px 9px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--ink-2);
}

.diff-chip.is-add {
  background: var(--ok-soft);
  color: var(--ok);
}

.diff-chip.is-mod {
  background: var(--blue-soft);
  color: var(--blue);
}

.diff-chip.is-del {
  background: var(--err-soft);
  color: var(--err);
}

.manifest-pre {
  margin: 0;
  padding: 14px 16px;
  border-radius: 14px;
  background: var(--surface-2);
  font-size: 12.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* Files tab */
.review-files-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.files-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 2px;
  border-bottom: 1px solid var(--line);
  flex-shrink: 0;
}

.files-bar-count {
  font-size: 12.5px;
  color: var(--muted);
}

.files-bar-digest {
  font-size: 12px;
  color: var(--muted);
}

.review-files {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(15rem, 19rem) 1fr;
}

.file-side {
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--line);
}

.file-preview {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.preview-head {
  padding: 10px 16px;
  border-bottom: 1px solid var(--line);
}

.preview-head h4 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-2);
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 16px;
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
  display: grid;
  place-items: center;
  height: 100%;
}

.companion-pre {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

/* Single-row compact decision bar footer */
.decision-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
}

.decision-input {
  flex: 1;
  min-width: 0;
  height: 36px;
  padding: 0 14px;
  border: 1px solid transparent;
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--ink);
  font: inherit;
  font-size: 13.5px;
  outline: none;
  transition:
    background 140ms ease,
    border-color 140ms ease,
    box-shadow 140ms ease;
}

.decision-input::placeholder {
  color: var(--muted);
}

.decision-input:focus {
  background: var(--bg);
  border-color: var(--blue-line);
  box-shadow: 0 0 0 3px var(--blue-soft);
}

.decision-input.needs-rationale {
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
  background: color-mix(in srgb, var(--warn-soft) 55%, var(--surface-2));
}

.decision-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.decided-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  width: 100%;
}

.decided-comment {
  margin: 0;
  font-size: 13.5px;
  color: var(--ink);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.decided-comment.muted {
  color: var(--muted);
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}

@media (max-width: 760px) {
  .signal-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .review-files {
    grid-template-columns: 1fr;
    grid-template-rows: 11rem 1fr;
  }
  .file-side {
    border-right: 0;
    border-bottom: 1px solid var(--line);
    padding: 8px 0;
  }
  .decision-bar {
    flex-direction: column;
    align-items: stretch;
  }
  .decision-actions {
    justify-content: flex-end;
  }
}
</style>
