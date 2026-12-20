<template>
  <AtlasAlertDialog
    :open="open"
    :title="title"
    status="warning"
    confirm-variant="primary"
    :confirm-label="t('common.confirm')"
    @confirm="emit('confirm')"
    @cancel="emit('confirm')"
  >
    <p>{{ body }}</p>
  </AtlasAlertDialog>
</template>

<script setup lang="ts">
import { computed } from "vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import { t } from "@/i18n";
import type { SessionConflictKind } from "@/lib/sessionAuth";

const props = defineProps<{
  open: boolean;
  kind: SessionConflictKind;
  message?: string | null;
}>();

const emit = defineEmits<{
  confirm: [];
}>();

const title = computed(() => t(`sessionConflict.${props.kind}.title`));

const body = computed(() =>
  props.message?.trim() ? props.message : t(`sessionConflict.${props.kind}.body`),
);
</script>
