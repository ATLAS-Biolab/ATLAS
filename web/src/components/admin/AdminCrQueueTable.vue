<template>
  <div v-if="!items.length" class="queue-empty">
    <AtlasIcon name="i-skill" />
    <span>{{ t("admin.skills.crEmpty") }}</span>
  </div>
  <div v-else class="atlas-table-root queue-table-root">
    <table class="atlas-table">
      <thead>
        <tr>
          <th>{{ t("admin.skills.colSkill") }}</th>
          <th>{{ t("admin.skills.submitter") }}</th>
          <th>{{ t("admin.skills.colReason") }}</th>
          <th>{{ t("admin.skills.colStatus") }}</th>
          <th>{{ t("admin.skills.colUpdated") }}</th>
          <th class="col-actions">{{ t("admin.skills.colActions") }}</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="req in items"
          :key="req.request_id"
          class="queue-row"
          tabindex="0"
          @click="emit('open', req)"
          @keydown.enter="emit('open', req)"
        >
          <td>
            <div class="cell-primary">
              <span class="cell-title mono">{{ req.skill_id }}</span>
              <span class="cell-sub mono">v{{ req.base_version }}</span>
            </div>
          </td>
          <td class="cell-muted">{{ formatSkillActor(req) }}</td>
          <td class="cell-reason-col">
            <span class="cell-reason" :title="req.reason || ''">
              {{ req.reason || "—" }}
            </span>
          </td>
          <td>
            <span class="status-pill" :data-state="statusState(req.status)">
              {{ tEnum("enums.skillRequestStatus", req.status) }}
            </span>
          </td>
          <td class="cell-time">{{ req.updated_at ? timeAgo(req.updated_at) : "—" }}</td>
          <td class="col-actions" @click.stop>
            <button
              type="button"
              class="row-act-btn"
              :class="{ 'is-primary': req.status === 'submitted' }"
              @click="emit('open', req)"
            >
              {{ req.status === "submitted" ? t("admin.skills.actionReview") : t("admin.skills.view") }}
            </button>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script setup lang="ts">
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type { SkillChangeRequest } from "@/composables/useSkills";
import { t, tEnum } from "@/i18n";
import { formatSkillActor } from "@/lib/communityReviewSummary";
import { timeAgo } from "@/lib/formatTime";

defineProps<{
  items: SkillChangeRequest[];
}>();

const emit = defineEmits<{
  open: [request: SkillChangeRequest];
}>();

function statusState(status: string): string {
  if (status === "approved") return "ok";
  if (status === "rejected") return "danger";
  return "warn";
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

.queue-table-root .atlas-table th.col-actions,
.queue-table-root .atlas-table td.col-actions {
  text-align: right;
}

.queue-row {
  cursor: pointer;
  outline: none;
}

.queue-row:focus-visible td {
  background: var(--surface-2);
}

.cell-primary {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cell-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}

.cell-sub {
  font-size: 11.5px;
  color: var(--muted);
}

.cell-muted {
  color: var(--ink-2);
  font-size: 13.5px;
  white-space: nowrap;
}

.cell-reason-col {
  max-width: 280px;
}

.cell-reason {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--muted);
}

.cell-time {
  color: var(--muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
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
  color: var(--ink-2);
}

.status-pill[data-state="ok"] {
  background: var(--ok-soft);
  color: var(--ok);
}

.status-pill[data-state="warn"] {
  background: var(--warn-soft);
  color: var(--warn);
}

.status-pill[data-state="danger"] {
  background: var(--err-soft);
  color: var(--err);
}

.col-actions {
  text-align: right;
  white-space: nowrap;
}

.row-act-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 12px;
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

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}
</style>
