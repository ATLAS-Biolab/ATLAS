<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { useProjectMembers } from "@/composables/useProjectMembers";
import { t, tEnum } from "@/i18n";
import { formatDateTime } from "@/lib/formatTime";
import { publicName } from "@/lib/publicName";
import type { ProjectInvitePreview } from "@/types/project";

const route = useRoute();
const router = useRouter();
const { previewInvite, acceptInvite } = useProjectMembers();

const token = computed(() => String(route.params.token || ""));
const preview = ref<ProjectInvitePreview | null>(null);
const loading = ref(true);
const joining = ref(false);
const error = ref("");
let loadSeq = 0;

const ownerName = computed(() => publicName(preview.value?.owner?.nickname));
const isExpired = computed(() => preview.value?.status === "expired");
const needsApproval = computed(() => preview.value?.join_mode === "approval");
const pending = computed(() => preview.value?.request_status === "pending");
const canJoin = computed(
  () =>
    preview.value !== null &&
    Boolean(preview.value.project) &&
    !preview.value.already_member &&
    preview.value.status === "active" &&
    !(needsApproval.value && pending.value),
);
const joinLabel = computed(() => {
  if (preview.value?.already_member) return t("projectInvite.open");
  if (needsApproval.value) return joining.value ? t("projectInvite.requesting") : t("projectInvite.request");
  return joining.value ? t("projectInvite.joining") : t("projectInvite.join");
});

function openProject(projectId: string) {
  void router.replace({ path: "/agent", query: { project: projectId } });
}

async function join() {
  const active = preview.value;
  if (!active?.project || joining.value) return;
  const seq = loadSeq;
  const activeToken = token.value;
  const projectId = active.project.id;
  if (active.already_member) {
    openProject(projectId);
    return;
  }
  joining.value = true;
  error.value = "";
  try {
    const result = await acceptInvite(activeToken);
    if (seq !== loadSeq) return;
    if (result.requestStatus) {
      preview.value = { ...active, request_status: result.requestStatus };
      return;
    }
    openProject(result.projectId || projectId);
  } catch (exc) {
    if (seq === loadSeq) {
      error.value = exc instanceof Error ? exc.message : t("projectInvite.acceptFailed");
    }
  } finally {
    if (seq === loadSeq) joining.value = false;
  }
}

async function load(nextToken: string) {
  const seq = ++loadSeq;
  preview.value = null;
  error.value = "";
  joining.value = false;
  if (!nextToken) {
    error.value = t("projectInvite.notFound");
    loading.value = false;
    return;
  }
  loading.value = true;
  try {
    const result = await previewInvite(nextToken);
    if (seq === loadSeq) preview.value = result;
  } catch {
    if (seq === loadSeq) error.value = t("projectInvite.notFound");
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

watch(token, (nextToken) => void load(nextToken), { immediate: true });
onUnmounted(() => {
  loadSeq += 1;
});
</script>

<template>
  <main class="main">
    <div class="scroll invite-scroll">
      <div class="invite-card">
        <div class="invite-ic"><AtlasIcon name="i-folder" size="lg" /></div>
        <div v-if="loading" class="atlas-hint">{{ t("common.loading") }}</div>
        <template v-else-if="preview && preview.project && !isExpired">
          <h1>{{ t("projectInvite.title", { name: preview.project.name }) }}</h1>
          <p class="invite-meta">
            {{ t("projectInvite.from", { owner: ownerName }) }}
            <template v-if="preview.expires_at">
              · {{ t("projectInvite.expires", { date: formatDateTime(preview.expires_at) }) }}
            </template>
            <template v-if="needsApproval">· {{ t("projectInvite.approvalNeeded") }}</template>
          </p>
          <p v-if="preview.already_member" class="invite-note">
            {{ t("projectInvite.alreadyMember") }}
          </p>
          <p v-else-if="needsApproval && pending" class="invite-note">
            {{ t("projectInvite.requestPending") }}
          </p>
          <p v-else-if="preview.status !== 'active'" class="invite-note err">
            {{ tEnum("enums.projectInviteStatus", preview.status) }} ·
            {{ t("projectInvite.unavailable") }}
          </p>
          <p
            v-if="needsApproval && preview.request_status === 'rejected' && canJoin"
            class="invite-note"
          >
            {{ t("projectInvite.requestRejected") }}
          </p>
          <p v-if="error" class="invite-note err">{{ error }}</p>
          <div class="invite-actions">
            <button
              v-if="preview.already_member || canJoin"
              type="button"
              class="atlas-btn atlas-btn-primary"
              :disabled="joining"
              @click="join"
            >
              {{ joinLabel }}
            </button>
            <button type="button" class="atlas-btn atlas-btn-ghost" @click="router.push('/projects')">
              {{ t("projectInvite.backToProjects") }}
            </button>
          </div>
        </template>
        <template v-else-if="preview && isExpired">
          <h1>{{ tEnum("enums.projectInviteStatus", preview.status) }}</h1>
          <p class="invite-note err">{{ t("projectInvite.unavailable") }}</p>
          <div class="invite-actions">
            <button type="button" class="atlas-btn atlas-btn-ghost" @click="router.push('/projects')">
              {{ t("projectInvite.backToProjects") }}
            </button>
          </div>
        </template>
        <template v-else>
          <h1>{{ t("projectInvite.notFound") }}</h1>
          <div class="invite-actions">
            <button type="button" class="atlas-btn atlas-btn-ghost" @click="router.push('/projects')">
              {{ t("projectInvite.backToProjects") }}
            </button>
          </div>
        </template>
      </div>
    </div>
  </main>
</template>

<style scoped>
.invite-scroll {
  padding: 2rem 1rem;
}

.invite-card {
  box-sizing: border-box;
  width: min(34rem, 100%);
  margin: auto;
  padding: 2rem;
  border-radius: 14px;
  border: 1px solid var(--atlas-border, rgba(127, 127, 127, 0.2));
  background: var(--atlas-bg-elevated, transparent);
  display: grid;
  gap: 0.75rem;
}

.invite-ic {
  color: var(--atlas-accent, inherit);
}

.invite-card h1 {
  margin: 0;
  font-size: 1.25rem;
}

.invite-meta {
  margin: 0;
  font-size: 0.85rem;
  color: var(--atlas-fg-muted);
}

.invite-note {
  margin: 0;
  font-size: 0.85rem;
}

.invite-note.err {
  color: var(--atlas-danger);
}

.invite-actions {
  display: flex;
  gap: 0.5rem;
  margin-top: 0.5rem;
}
</style>
