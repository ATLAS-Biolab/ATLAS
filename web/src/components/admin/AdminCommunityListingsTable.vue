<template>
  <div v-if="!items.length" class="queue-empty">
    <AtlasIcon name="i-skill" />
    <span>{{ t("admin.skills.communityEmpty") }}</span>
  </div>
  <div v-else class="atlas-table-root queue-table-root">
    <table class="atlas-table">
      <thead>
        <tr>
          <th>{{ t("admin.skills.colSkill") }}</th>
          <th>{{ t("admin.skills.colPublisher") }}</th>
          <th>{{ t("admin.skills.colStatus") }}</th>
          <th class="col-num">{{ t("admin.skills.colUsage") }}</th>
          <th class="col-actions">{{ t("admin.skills.colActions") }}</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="listing in items"
          :key="listing.skill_id"
          :class="{ 'is-muted-row': listing.status !== 'published' }"
        >
          <td>
            <div class="cell-primary">
              <div class="cell-title-row">
                <span class="cell-title" :title="listing.name || listing.skill_id">
                  {{ listing.name || listing.skill_id }}
                </span>
                <span class="cell-ver mono">v{{ listing.version || "—" }}</span>
              </div>
              <span class="cell-sub mono">{{ listing.skill_id }}</span>
              <span v-if="listing.status_reason" class="cell-reason" :title="listing.status_reason">
                {{ listing.status_reason }}
              </span>
            </div>
          </td>
          <td class="cell-muted">{{ formatSkillActor(listing) }}</td>
          <td>
            <span class="status-pill" :data-state="statusState(listing.status)">
              {{ statusLabel(listing.status) }}
            </span>
          </td>
          <td class="col-num cell-usage">
            <span>{{ t("admin.skills.communityEnabledUsers", { n: listing.enabled_user_count }) }}</span>
            <span class="sep">·</span>
            <span>{{ t("portal.skills.copyCount", { n: listing.copy_count }) }}</span>
          </td>
          <td class="col-actions">
            <div class="row-actions">
              <button
                v-if="listing.status === 'published'"
                type="button"
                class="row-act-btn"
                :disabled="busy || busyId === listing.skill_id"
                @click="emit('view', listing)"
              >
                {{ t("admin.skills.view") }}
              </button>
              <button
                v-if="listing.status === 'published'"
                type="button"
                class="row-act-btn is-primary"
                :disabled="busy || busyId === listing.skill_id"
                @click="emit('promote', listing)"
              >
                {{ t("admin.skills.promoteAction") }}
              </button>
              <button
                v-if="listing.status === 'published'"
                type="button"
                class="row-act-btn is-danger"
                :disabled="busy || busyId === listing.skill_id"
                @click="emit('takedown', listing)"
              >
                {{ t("admin.skills.takedownAction") }}
              </button>
              <button
                v-if="listing.status === 'taken_down'"
                type="button"
                class="row-act-btn is-primary"
                :disabled="busy || busyId === listing.skill_id || !listing.files_present"
                @click="emit('restore', listing)"
              >
                {{ t("admin.skills.restoreCommunity") }}
              </button>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script setup lang="ts">
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type { AdminCommunityListing } from "@/composables/useSkills";
import { t } from "@/i18n";
import { formatSkillActor } from "@/lib/communityReviewSummary";

defineProps<{
  items: AdminCommunityListing[];
  busy: boolean;
  busyId: string | null;
}>();

const emit = defineEmits<{
  view: [listing: AdminCommunityListing];
  promote: [listing: AdminCommunityListing];
  takedown: [listing: AdminCommunityListing];
  restore: [listing: AdminCommunityListing];
}>();

function statusState(status: AdminCommunityListing["status"]): string {
  if (status === "published") return "ok";
  if (status === "taken_down") return "danger";
  return "muted";
}

function statusLabel(status: AdminCommunityListing["status"]): string {
  if (status === "published") return t("admin.skills.communityStatusPublished");
  if (status === "taken_down") return t("admin.skills.communityStatusTakenDown");
  return t("admin.skills.communityStatusUnpublished");
}
</script>

<style scoped>
.queue-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 56px 20px;
  border-radius: 20px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 13.5px;
}

.queue-table-root {
  overflow-x: auto;
}

.queue-table-root .atlas-table th,
.queue-table-root .atlas-table td {
  text-align: left;
}

.queue-table-root .atlas-table th.col-num,
.queue-table-root .atlas-table td.col-num,
.queue-table-root .atlas-table th.col-actions,
.queue-table-root .atlas-table td.col-actions {
  text-align: right;
}

.is-muted-row td {
  opacity: 0.72;
}

.cell-primary {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-width: 340px;
}

.cell-title-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
}

.cell-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
  letter-spacing: -0.01em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-ver {
  flex: none;
  font-size: 11.5px;
  color: var(--muted);
}

.cell-sub {
  font-size: 11.5px;
  color: var(--muted-2, var(--muted));
}

.cell-reason {
  font-size: 12px;
  color: var(--err);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-muted {
  color: var(--ink-2);
  font-size: 13.5px;
  white-space: nowrap;
}

.col-num {
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.cell-usage {
  color: var(--muted);
  font-size: 12.5px;
}

.sep {
  margin: 0 5px;
  opacity: 0.5;
}

.status-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: var(--r-pill, 999px);
  font-size: 12px;
  font-weight: 550;
  white-space: nowrap;
  background: var(--surface-2);
  color: var(--muted);
}

.status-pill[data-state="ok"] {
  background: var(--ok-soft);
  color: var(--ok);
}

.status-pill[data-state="danger"] {
  background: var(--err-soft);
  color: var(--err);
}

.col-actions {
  text-align: right;
  white-space: nowrap;
}

.row-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.row-act-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 11px;
  border-radius: var(--r-pill, 999px);
  border: 1px solid transparent;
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

.row-act-btn:hover:not(:disabled) {
  background: var(--surface-3);
  color: var(--ink);
}

.row-act-btn:active:not(:disabled) {
  transform: scale(0.97);
}

.row-act-btn.is-primary {
  background: var(--blue-soft);
  color: var(--blue);
}

.row-act-btn.is-primary:hover:not(:disabled) {
  background: color-mix(in srgb, var(--blue) 16%, var(--bg));
}

.row-act-btn.is-danger {
  color: var(--err);
}

.row-act-btn.is-danger:hover:not(:disabled) {
  background: var(--err-soft);
}

.row-act-btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}
</style>
