<template>
  <Teleport to="body">
    <BaseDialog
      :open="true"
      :title="t('admin.skills.revisionsTitle', { name: skill.name || skill.skill_id })"
      :description="`${skill.skill_id} · ${t('admin.skills.currentVersionLabel', { version: currentVersion || skill.version || '—' })}`"
      size="xl"
      @close="emit('close')"
    >
      <div class="rev-shell">
        <aside class="rev-list">
          <p v-if="loadingList" class="rev-state">{{ t("common.loading") }}</p>
          <p v-else-if="listError" class="rev-state err">{{ listError }}</p>
          <p v-else-if="!revisions.length" class="rev-state">{{ t("admin.skills.revisionsEmpty") }}</p>
          <button
            v-for="rev in revisions"
            :key="rev.revision_id"
            type="button"
            class="rev-row"
            :class="{ active: selectedId === rev.revision_id }"
            @click="selectRevision(rev)"
          >
            <div class="rev-row-top">
              <span class="mono rev-ver">v{{ rev.version }}</span>
              <span class="rev-source">{{ rev.source }}</span>
            </div>
            <div class="rev-row-meta">
              <span>{{ timeAgo(rev.created_at) }}</span>
              <span class="mono">{{ rev.package_digest.slice(0, 8) }}</span>
            </div>
          </button>
        </aside>

        <section class="rev-detail">
          <p v-if="!selectedId" class="rev-state">{{ t("admin.skills.revisionsSelectHint") }}</p>
          <p v-else-if="loadingDiff" class="rev-state">{{ t("common.loading") }}</p>
          <p v-else-if="diffError" class="rev-state err">{{ diffError }}</p>
          <template v-else-if="diffData">
            <header class="rev-detail-head">
              <AtlasPillSwitch :count="2" :index="pane === 'diff' ? 0 : 1">
                <button
                  type="button"
                  :class="{ active: pane === 'diff' }"
                  @click="pane = 'diff'"
                >
                  {{ t("portal.skills.versionDiffVsCurrent") }}
                </button>
                <button
                  type="button"
                  :class="{ active: pane === 'content' }"
                  @click="pane = 'content'"
                >
                  {{ t("portal.skills.versionContent") }}
                </button>
              </AtlasPillSwitch>
              <button
                type="button"
                class="atlas-btn atlas-btn-primary atlas-btn-sm"
                :disabled="rollingBack"
                @click="confirmRollback = true"
              >
                <AtlasIcon name="i-refresh" size="sm" />
                {{ t("admin.skills.rollbackAction") }}
              </button>
            </header>

            <div v-if="hasCompanionChanges" class="rev-companions">
              <span
                v-for="p in diffData.companions_added"
                :key="`+${p}`"
                class="rev-chip add mono"
              >
                + {{ p }}
              </span>
              <span
                v-for="p in diffData.companions_modified"
                :key="`~${p}`"
                class="rev-chip mod mono"
              >
                ~ {{ p }}
              </span>
              <span
                v-for="p in diffData.companions_removed"
                :key="`-${p}`"
                class="rev-chip rem mono"
              >
                - {{ p }}
              </span>
            </div>

            <p v-if="confirmRollback" class="rev-confirm-bar">
              <span>
                {{
                  t("admin.skills.rollbackConfirmHint", {
                    version: diffData.revision.version,
                  })
                }}
              </span>
              <span class="rev-confirm-btns">
                <button
                  type="button"
                  class="atlas-btn atlas-btn-sm"
                  :disabled="rollingBack"
                  @click="confirmRollback = false"
                >
                  {{ t("common.cancel") }}
                </button>
                <button
                  type="button"
                  class="atlas-btn atlas-btn-danger atlas-btn-sm"
                  :disabled="rollingBack"
                  @click="doRollback"
                >
                  {{ t("admin.skills.rollbackConfirmButton") }}
                </button>
              </span>
            </p>

            <div class="rev-code-wrap">
              <pre v-if="pane === 'diff'" class="rev-pre mono">{{
                diffData.diff_text || t("portal.skills.versionNoDiff")
              }}</pre>
              <pre v-else class="rev-pre mono">{{ diffData.from_content }}</pre>
            </div>
          </template>
        </section>
      </div>

      <template #footer>
        <button type="button" class="atlas-btn" @click="emit('close')">
          {{ t("common.close") }}
        </button>
      </template>
    </BaseDialog>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import {
  type PlatformSkillRevision,
  type PlatformSkillRevisionDiff,
  useSkills,
} from "@/composables/useSkills";
import { t } from "@/i18n";
import { timeAgo } from "@/lib/formatTime";

const props = defineProps<{
  skill: { skill_id: string; name: string; version?: string };
}>();

const emit = defineEmits<{
  close: [];
  rolledBack: [payload: { skill_id: string; version: string }];
}>();

const {
  fetchPlatformSkillRevisions,
  fetchPlatformSkillRevisionDiff,
  rollbackPlatformSkillRevision,
} = useSkills();

const revisions = ref<PlatformSkillRevision[]>([]);
const currentVersion = ref<string | null>(props.skill.version ?? null);
const loadingList = ref(false);
const listError = ref("");

const selectedId = ref<string | null>(null);
const diffData = ref<PlatformSkillRevisionDiff | null>(null);
const loadingDiff = ref(false);
const diffError = ref("");
const pane = ref<"diff" | "content">("diff");
const confirmRollback = ref(false);
const rollingBack = ref(false);

const hasCompanionChanges = computed(() => {
  if (!diffData.value) return false;
  return (
    diffData.value.companions_added.length > 0 ||
    diffData.value.companions_removed.length > 0 ||
    diffData.value.companions_modified.length > 0
  );
});

async function loadList() {
  loadingList.value = true;
  listError.value = "";
  try {
    const res = await fetchPlatformSkillRevisions(props.skill.skill_id);
    revisions.value = res.items;
    currentVersion.value = res.current_version;
    if (res.items.length > 0 && !selectedId.value) {
      await selectRevision(res.items[0]);
    }
  } catch (exc) {
    listError.value =
      exc instanceof Error ? exc.message : t("admin.skills.revisionsLoadFailed");
  } finally {
    loadingList.value = false;
  }
}

async function selectRevision(rev: PlatformSkillRevision) {
  selectedId.value = rev.revision_id;
  confirmRollback.value = false;
  loadingDiff.value = true;
  diffError.value = "";
  try {
    const fetched = await fetchPlatformSkillRevisionDiff(props.skill.skill_id, rev.revision_id);
    if (selectedId.value !== rev.revision_id) return;
    diffData.value = fetched;
  } catch (exc) {
    if (selectedId.value !== rev.revision_id) return;
    diffData.value = null;
    diffError.value =
      exc instanceof Error ? exc.message : t("admin.skills.revisionsLoadFailed");
  } finally {
    if (selectedId.value === rev.revision_id) {
      loadingDiff.value = false;
    }
  }
}

async function doRollback() {
  if (!selectedId.value) return;
  rollingBack.value = true;
  diffError.value = "";
  try {
    const res = await rollbackPlatformSkillRevision(props.skill.skill_id, selectedId.value);
    confirmRollback.value = false;
    emit("rolledBack", { skill_id: props.skill.skill_id, version: res.version });
    emit("close");
  } catch (exc) {
    diffError.value =
      exc instanceof Error ? exc.message : t("admin.skills.rollbackFailed");
  } finally {
    rollingBack.value = false;
  }
}

onMounted(() => {
  void loadList();
});
</script>

<style scoped>
.rev-shell {
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  gap: 16px;
  min-height: 420px;
  max-height: 68vh;
}
.rev-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow-y: auto;
  border-right: 1px solid var(--line);
  padding-right: 12px;
}
.rev-row {
  text-align: left;
  padding: 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: transparent;
  color: inherit;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rev-row:hover {
  border-color: var(--accent, var(--blue));
}
.rev-row.active {
  border-color: var(--accent, var(--blue));
  background: color-mix(in srgb, var(--accent, #2563eb) 10%, transparent);
}
.rev-row-top,
.rev-row-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.rev-ver {
  font-weight: 600;
  font-size: 13px;
}
.rev-source {
  font-size: 11px;
  color: var(--muted);
}
.rev-row-meta {
  font-size: 11px;
  color: var(--muted);
}
.rev-detail {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  gap: 10px;
}
.rev-detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.rev-companions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.rev-chip {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
}
.rev-chip.add {
  color: var(--green, #16a34a);
}
.rev-chip.mod {
  color: var(--amber, #d97706);
}
.rev-chip.rem {
  color: var(--red, #dc2626);
}
.rev-confirm-bar {
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--red, #dc2626) 40%, var(--line));
  background: color-mix(in srgb, var(--red, #dc2626) 8%, transparent);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 12.5px;
}
.rev-confirm-btns {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
.rev-code-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 12px;
  background: var(--bg-soft, transparent);
}
.rev-pre {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
.rev-state {
  color: var(--muted);
  font-size: 13px;
  margin: 8px 0;
}
.rev-state.err {
  color: var(--red, #dc2626);
}
@media (max-width: 720px) {
  .rev-shell {
    grid-template-columns: 1fr;
  }
  .rev-list {
    border-right: none;
    border-bottom: 1px solid var(--line);
    padding-right: 0;
    padding-bottom: 10px;
    max-height: 160px;
  }
}
</style>
