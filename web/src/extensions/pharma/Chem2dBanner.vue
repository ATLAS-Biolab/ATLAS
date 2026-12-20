<script setup lang="ts">
import { computed } from "vue";
import { t } from "@/i18n";
import { openChemWorkspaceFile } from "./actions";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  path: string;
  projectId?: string | null;
  sessionId?: string | null;
}>();

const visible = computed(() => Boolean(props.path));

function openInEditor() {
  openChemWorkspaceFile(props.path, {
    projectId: props.projectId,
    sessionId: props.sessionId,
  });
}
</script>

<template>
  <div v-if="visible" class="preview-chem-banner" role="status">
    <span class="preview-chem-banner-text">{{ t("preview.chemEditor.openInEditorHint") }}</span>
    <button
      type="button"
      class="preview-chem-banner-btn"
      @click="openInEditor"
    >
      {{ t("preview.chemEditor.editFile") }}
    </button>
  </div>
</template>

<style scoped>
.preview-chem-banner {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 14px;
  font-size: 12px;
  color: var(--muted, var(--atlas-fg-subtle));
  background: var(--surface-2, var(--atlas-surface-alt));
  border-bottom: 1px solid var(--line, var(--atlas-border));
}

.preview-chem-banner-text {
  flex: 1;
  min-width: 0;
}

.preview-chem-banner-btn {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border: 1px solid var(--line, var(--atlas-border));
  border-radius: var(--r-sm, 6px);
  background: var(--bg, var(--atlas-surface));
  color: var(--ink, var(--atlas-fg));
  font-size: 12px;
  cursor: pointer;
}

.preview-chem-banner-btn:hover:not(:disabled) {
  background: var(--surface-2, var(--atlas-surface-alt));
}
</style>
