<template>
  <div v-if="!items.length" class="queue-empty">
    <AtlasIcon name="i-skill" />
    <span>{{ t("admin.skills.agentEmpty") }}</span>
  </div>
  <div v-else class="atlas-table-root queue-table-root">
    <table class="atlas-table">
      <thead>
        <tr>
          <th>{{ t("admin.skills.colSkill") }}</th>
          <th>{{ t("admin.skills.colBoundAgents") }}</th>
          <th class="col-num">{{ t("admin.skills.colCompanions") }}</th>
          <th class="col-actions">{{ t("admin.skills.colActions") }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="skill in items" :key="skill.skill_id">
          <td>
            <div class="cell-primary">
              <div class="cell-title-row">
                <span class="cell-title" :title="skill.name || skill.skill_id">
                  {{ skill.name || skill.skill_id }}
                </span>
                <span class="cell-ver mono">v{{ skill.version || "—" }}</span>
              </div>
              <span class="cell-sub mono">{{ skill.skill_id }}</span>
              <span v-if="skill.description" class="cell-desc" :title="skill.description">
                {{ skill.description }}
              </span>
            </div>
          </td>
          <td>
            <div v-if="skill.bound_agents.length" class="bound-pills">
              <span
                v-for="ag in skill.bound_agents"
                :key="ag.agent_id"
                class="bound-pill"
                :title="ag.agent_id"
              >
                {{ ag.name || ag.agent_id }}
              </span>
            </div>
            <span v-else class="cell-muted">{{ t("admin.skills.unbound") }}</span>
          </td>
          <td class="col-num cell-muted">
            {{ t("admin.skills.packageFileCount", { n: skill.companion_count }) }}
          </td>
          <td class="col-actions">
            <div class="row-actions">
              <button
                type="button"
                class="row-act-btn is-primary"
                :disabled="busy || busyId === skill.skill_id"
                @click="emit('overwrite', skill)"
              >
                {{ t("admin.skills.overwriteUpload") }}
              </button>
              <button
                type="button"
                class="row-act-btn"
                :disabled="busy || busyId === skill.skill_id"
                @click="emit('download', skill)"
              >
                {{ t("admin.skills.downloadPackage") }}
              </button>
              <button
                type="button"
                class="row-act-btn is-danger"
                :disabled="busy || busyId === skill.skill_id"
                @click="emit('delete', skill)"
              >
                {{ t("common.delete") }}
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
import type { AgentSkillItem } from "@/composables/useSkills";
import { t } from "@/i18n";

defineProps<{
  items: AgentSkillItem[];
  busy: boolean;
  busyId: string | null;
}>();

const emit = defineEmits<{
  overwrite: [skill: AgentSkillItem];
  download: [skill: AgentSkillItem];
  delete: [skill: AgentSkillItem];
}>();
</script>

<style scoped>
.queue-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 48px 16px;
  color: var(--ink-3);
  font-size: 13px;
}

.cell-primary {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.cell-title-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.cell-title {
  font-weight: 500;
  color: var(--ink-1);
}

.cell-ver,
.cell-sub {
  font-size: 11px;
  color: var(--ink-3);
}

.cell-desc {
  font-size: 12px;
  color: var(--ink-2);
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-muted {
  color: var(--ink-3);
  font-size: 12px;
}

.bound-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.bound-pill {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--bg-2);
  border: 1px solid var(--border-1);
  color: var(--ink-1);
}

.col-num {
  text-align: right;
  white-space: nowrap;
}

.col-actions {
  text-align: right;
  white-space: nowrap;
}

.row-actions {
  display: inline-flex;
  gap: 6px;
}

.row-act-btn {
  padding: 4px 10px;
  border-radius: var(--r-sm, 6px);
  border: 1px solid var(--border-1);
  background: transparent;
  color: var(--ink-1);
  font-size: 12px;
  cursor: pointer;
}

.row-act-btn:hover:not(:disabled) {
  background: var(--bg-2);
}

.row-act-btn.is-primary {
  color: var(--accent, #2563eb);
  border-color: color-mix(in srgb, var(--accent, #2563eb) 35%, transparent);
}

.row-act-btn.is-danger {
  color: var(--danger, #dc2626);
  border-color: color-mix(in srgb, var(--danger, #dc2626) 35%, transparent);
}

.row-act-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
