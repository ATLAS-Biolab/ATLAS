<template>
  <Teleport to="body">
    <div class="cr-review">
      <BaseDialog
        :open="true"
        :title="request.skill_id"
        :description="headerMeta"
        :status="tEnum('enums.skillRequestStatus', request.status)"
        :status-tone="statusTone"
        :dismissible="!busy"
        size="xl"
        fill
        @close="emit('close')"
      >
        <div class="cr-body">
          <div v-if="request.reason" class="cr-reason-card">
            <span class="cr-reason-label">{{ t("admin.skills.colReason") }}</span>
            <p class="cr-reason">{{ request.reason }}</p>
          </div>
          <p v-if="loading" class="cr-state">{{ t("common.loading") }}</p>

          <section v-if="request.diff" class="cr-block">
            <h4>{{ t("admin.skills.diffLabel") }}</h4>
            <pre class="cr-pre mono">{{ request.diff }}</pre>
          </section>

          <section v-if="request.proposed_content" class="cr-block">
            <h4>{{ t("admin.skills.fullContentLabel") }}</h4>
            <pre class="cr-pre mono">{{ request.proposed_content }}</pre>
          </section>
        </div>

        <template #footer>
          <div v-if="request.status === 'submitted'" class="decision-bar">
            <input
              :value="comment"
              type="text"
              class="decision-input"
              :placeholder="t('admin.skills.reviewCommentPlaceholder')"
              :disabled="busy"
              @input="onComment"
            />
            <div class="decision-actions">
              <button type="button" class="atlas-btn" :disabled="busy" @click="emit('close')">
                {{ t("common.cancel") }}
              </button>
              <button
                type="button"
                class="atlas-btn atlas-btn-danger"
                :disabled="busy"
                @click="emit('reject')"
              >
                {{ t("admin.skills.crReject") }}
              </button>
              <button
                type="button"
                class="atlas-btn atlas-btn-primary"
                :disabled="busy"
                @click="emit('approve')"
              >
                {{ t("admin.skills.crApprove") }}
              </button>
            </div>
          </div>
          <div v-else class="decided-bar">
            <p class="decided-comment" :class="{ muted: !request.review_comment }">
              {{ request.review_comment || t("admin.skills.reviewCommentEmpty") }}
            </p>
            <button type="button" class="atlas-btn atlas-btn-primary" @click="emit('close')">
              {{ t("common.close") }}
            </button>
          </div>
        </template>
      </BaseDialog>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import type { SkillChangeRequest } from "@/composables/useSkills";
import { t, tEnum } from "@/i18n";
import { formatSkillActor } from "@/lib/communityReviewSummary";

const props = defineProps<{
  request: SkillChangeRequest & { proposed_content?: string };
  comment: string;
  loading: boolean;
  busy: boolean;
}>();

const emit = defineEmits<{
  close: [];
  approve: [];
  reject: [];
  "update:comment": [value: string];
}>();

const headerMeta = computed(() =>
  `v${props.request.base_version} · ${formatSkillActor(props.request)}`,
);

const statusTone = computed(() => {
  if (props.request.status === "approved") return "accent";
  if (props.request.status === "rejected") return "danger";
  return "default";
});

function onComment(event: Event) {
  emit("update:comment", (event.target as HTMLInputElement).value);
}
</script>

<style scoped>
.cr-review :deep(section.dialog.dialog-xl) {
  width: min(100%, 62rem);
  height: min(84vh, 50rem);
  border-radius: 20px;
  padding: 20px 22px 16px;
}

.cr-review :deep(section.dialog .dialog-body) {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.cr-review :deep(section.dialog footer) {
  display: block;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.cr-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cr-reason-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border-radius: 14px;
  background: var(--surface-2);
}

.cr-reason-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--muted);
}

.cr-reason {
  margin: 0;
  font-size: 13.5px;
  color: var(--ink);
  line-height: 1.5;
  white-space: pre-wrap;
}

.cr-state {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}

.cr-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-block h4 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-2);
}

.cr-pre {
  margin: 0;
  padding: 14px 16px;
  border-radius: 14px;
  background: var(--surface-2);
  font-size: 12.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 38vh;
  overflow: auto;
}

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
}

.decision-input:focus {
  background: var(--bg);
  border-color: var(--blue-line);
  box-shadow: 0 0 0 3px var(--blue-soft);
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
}

.decided-comment.muted {
  color: var(--muted);
}

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}
</style>
