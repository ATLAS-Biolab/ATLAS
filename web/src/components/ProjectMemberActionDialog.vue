<template>
  <AtlasAlertDialog
    :open="open"
    :title="title"
    :status="action === 'transfer' ? 'accent' : 'danger'"
    :confirm-variant="action === 'transfer' ? 'primary' : 'danger'"
    :confirm-label="confirmLabel"
    :cancel-label="t('common.cancel')"
    :busy="busy || loading"
    dismissible
    @cancel="emit('close')"
    @confirm="confirm"
  >
    <p v-if="loading">{{ t("common.loading") }}</p>
    <template v-else>
      <p v-if="action === 'transfer'">
        {{ t("projectMembers.transferLead", { name: targetName, project: projectName }) }}
      </p>
      <template v-else>
        <p>
          {{
            action === "leave"
              ? t("projectMembers.leaveLead", { project: projectName })
              : t("projectMembers.removeLead", { name: targetName, project: projectName })
          }}
        </p>
        <ul class="pma-list">
          <li>{{ t("projectMembers.impactWorkspace") }}</li>
          <li>{{ t("projectMembers.impactSessions", { count: impact?.session_count ?? 0 }) }}</li>
          <li v-if="impact?.owned_shared_files">
            {{
              impact.owned_shared_bytes
                ? t("projectMembers.impactSharedBytes", {
                    count: impact.owned_shared_files,
                    size: formatBytes(impact.owned_shared_bytes),
                  })
                : t("projectMembers.impactShared", { count: impact.owned_shared_files })
            }}
          </li>
          <li>{{ t("projectMembers.impactSnapshots") }}</li>
          <li>{{ t("projectMembers.impactNoRestore") }}</li>
        </ul>
      </template>
      <p v-if="error">{{ error }}</p>
    </template>
  </AtlasAlertDialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import { useProjectMembers, type DepartureImpact } from "@/composables/useProjectMembers";
import { t } from "@/i18n";
import { formatBytes } from "@/lib/formatNumber";
import { publicName } from "@/lib/publicName";
import type { ProjectMemberItem } from "@/types/project";

export type MemberAction = "leave" | "remove" | "transfer";

const props = defineProps<{
  open: boolean;
  action: MemberAction;
  projectId: string | null;
  projectName: string;
  member: ProjectMemberItem | null;
}>();

const emit = defineEmits<{ close: []; done: [action: MemberAction, cleanupFailed: boolean] }>();

const { departureImpact, leaveProject, removeMember, transferOwnership } = useProjectMembers();

const loading = ref(false);
const busy = ref(false);
const error = ref("");
const impact = ref<DepartureImpact | null>(null);

const targetName = computed(() => publicName(props.member?.nickname));
const title = computed(() => {
  if (props.action === "leave") return t("projectMembers.leaveTitle");
  if (props.action === "remove") return t("projectMembers.removeTitle");
  return t("projectMembers.transferTitle");
});
const confirmLabel = computed(() => {
  if (props.action === "leave") return t("projectMembers.leave");
  if (props.action === "remove") return t("projectMembers.remove");
  return t("projectMembers.transfer");
});

function describe(exc: unknown): string {
  return exc instanceof Error ? exc.message : t("common.error.save");
}

async function confirm() {
  if (!props.projectId || !props.member) return;
  busy.value = true;
  error.value = "";
  try {
    let cleanupFailed = false;
    if (props.action === "leave") {
      cleanupFailed = (await leaveProject(props.projectId)).status !== "done";
    } else if (props.action === "remove") {
      cleanupFailed = (await removeMember(props.projectId, props.member.user_id)).status !== "done";
    } else {
      await transferOwnership(props.projectId, props.member.user_id);
    }
    emit("done", props.action, cleanupFailed);
    emit("close");
  } catch (exc) {
    error.value = describe(exc);
  } finally {
    busy.value = false;
  }
}

watch(
  () => [props.open, props.action, props.member?.user_id] as const,
  async ([open, action, userId]) => {
    if (!open || !props.projectId || !userId) return;
    error.value = "";
    impact.value = null;
    if (action === "transfer") return;
    loading.value = true;
    try {
      impact.value = await departureImpact(props.projectId, userId);
    } catch (exc) {
      error.value = describe(exc);
    } finally {
      loading.value = false;
    }
  },
  { immediate: true },
);
</script>

<style scoped>
.pma {
  display: grid;
  gap: 0.6rem;
}

.pma-lead {
  margin: 0;
  line-height: 1.6;
}

.pma-list {
  margin: 0;
  padding-left: 1.1rem;
  display: grid;
  gap: 0.25rem;
  font-size: 0.85rem;
  line-height: 1.5;
  color: var(--atlas-fg-muted);
}

.pma-note {
  margin: 0;
  font-size: 0.8rem;
  line-height: 1.5;
  color: var(--atlas-fg-muted);
}

.pma-note.err {
  color: var(--atlas-danger);
}
</style>
