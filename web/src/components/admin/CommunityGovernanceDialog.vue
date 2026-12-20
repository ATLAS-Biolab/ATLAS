<template>
  <Teleport to="body">
    <BaseDialog
      :open="true"
      :dismissible="!busy"
      :title="dialogTitle"
      :description="`${listing.skill_id} · v${listing.version} · ${listing.publisher_username}`"
      size="md"
      @close="emit('close')"
    >
      <div class="gov-body">
        <template v-if="mode === 'takedown'">
          <textarea
            v-model="reason"
            class="atlas-textarea"
            rows="3"
            :disabled="busy"
            :placeholder="t('admin.skills.takedownReasonPlaceholder')"
          />
          <label class="gov-check">
            <input v-model="purgeFiles" type="checkbox" class="atlas-check" :disabled="busy" />
            <span>{{ t("admin.skills.takedownPurgeFiles") }}</span>
          </label>
        </template>
        <template v-else>
          <input
            v-model="promoteName"
            class="atlas-input"
            :disabled="busy"
            :placeholder="t('admin.skills.promoteNamePlaceholder')"
          />
        </template>
      </div>

      <template #footer>
        <div class="gov-actions">
          <button type="button" class="atlas-btn" :disabled="busy" @click="emit('close')">
            {{ t("common.cancel") }}
          </button>
          <button
            v-if="mode === 'takedown'"
            type="button"
            class="atlas-btn atlas-btn-danger"
            :disabled="busy || !reason.trim()"
            @click="emit('takedown', { reason: reason.trim(), purgeFiles })"
          >
            {{ t("admin.skills.takedownConfirm") }}
          </button>
          <button
            v-else
            type="button"
            class="atlas-btn atlas-btn-primary"
            :disabled="busy"
            @click="emit('promote', { name: promoteName.trim() || undefined })"
          >
            {{ t("admin.skills.promoteConfirm") }}
          </button>
        </div>
      </template>
    </BaseDialog>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import type { AdminCommunityListing } from "@/composables/useSkills";
import { t } from "@/i18n";

const props = defineProps<{
  listing: AdminCommunityListing;
  mode: "takedown" | "promote";
  busy: boolean;
}>();

const emit = defineEmits<{
  close: [];
  takedown: [payload: { reason: string; purgeFiles: boolean }];
  promote: [payload: { name?: string }];
}>();

const reason = ref("");
const purgeFiles = ref(false);
const promoteName = ref("");

watch(
  () => [props.listing.skill_id, props.mode],
  () => {
    reason.value = "";
    purgeFiles.value = false;
    promoteName.value = "";
  },
  { immediate: true },
);

const dialogTitle = computed(() =>
  props.mode === "takedown"
    ? t("admin.skills.takedownTitle", { name: props.listing.name || props.listing.skill_id })
    : t("admin.skills.promoteTitle", { name: props.listing.name || props.listing.skill_id }),
);
</script>

<style scoped>
.gov-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.gov-check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12.5px;
  color: var(--atlas-danger, var(--err, #dc2626));
  cursor: pointer;
  line-height: 1.45;
}
.gov-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
