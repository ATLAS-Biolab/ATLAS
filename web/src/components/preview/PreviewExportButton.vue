<script setup lang="ts">
import { computed, ref } from "vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import { t } from "@/i18n";
import { downloadMarkdownAsPdf } from "@/lib/markdownPdf";
import { previewKindFromPath } from "@/lib/previewKind";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();

const props = withDefaults(
  defineProps<{
    path?: string | null;
    content?: string;
    filename?: string;
    buttonClass?: string;
    projectId?: string | null;
    sessionId?: string | null;
  }>(),
  {
    path: null,
    content: "",
    filename: "",
    buttonClass: "",
  },
);

const exporting = ref(false);

const visible = computed(
  () => Boolean(props.path) && previewKindFromPath(props.path) === "markdown",
);

const canExport = computed(() => visible.value && Boolean(props.content?.trim()));

const exportName = computed(() => {
  if (props.filename) return props.filename;
  const path = props.path || "";
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] || "document";
});

async function exportPdf() {
  if (!canExport.value || exporting.value) return;
  exporting.value = true;
  try {
    await downloadMarkdownAsPdf({
      filename: exportName.value,
      content: props.content,
      projectId: props.projectId,
      sessionId: props.sessionId,
      basePath: props.path,
      authToken: auth.authSessionId,
    });
  } catch (exc) {
    console.error("[preview-export]", exc);
  } finally {
    exporting.value = false;
  }
}
</script>

<template>
  <button
    v-if="visible"
    type="button"
    :class="buttonClass"
    :title="t('preview.exportPdf')"
    :disabled="!canExport || exporting"
    @click="exportPdf"
  >
    <FileTypeGlyph filename="export.pdf" compact />
  </button>
</template>
