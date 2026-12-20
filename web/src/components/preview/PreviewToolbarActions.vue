<script setup lang="ts">
import { computed } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import PreviewExportButton from "@/components/preview/PreviewExportButton.vue";
import PreviewTextCopyButton from "@/components/preview/PreviewTextCopyButton.vue";
import { getPreviewTools } from "@/extensions/registry";
import { t } from "@/i18n";
import { fileBasename } from "@/lib/previewTabs";

const props = withDefaults(
  defineProps<{
    path?: string | null;
    content?: string;
    filename?: string;
    projectId?: string | null;
    sessionId?: string | null;
    buttonClass?: string;
    showDownload?: boolean;
    showExport?: boolean;
    downloading?: boolean;
    /** False on standalone file browser pages without a live chat/editor session. */
    inSession?: boolean;
  }>(),
  {
    path: null,
    content: "",
    filename: "",
    projectId: null,
    sessionId: null,
    buttonClass: "preview-tool",
    showDownload: true,
    showExport: true,
    downloading: false,
    inSession: true,
  },
);

const emit = defineEmits<{
  download: [path: string];
}>();

const resolvedFilename = computed(() => props.filename || fileBasename(props.path || ""));
const visibleTools = computed(() =>
  getPreviewTools().filter((tool) => props.inSession || !tool.requiresSession),
);
</script>

<template>
  <component
    :is="tool.component"
    v-for="tool in visibleTools"
    :key="tool.id"
    :path="path"
    :content="content"
    :filename="resolvedFilename"
    :project-id="projectId"
    :session-id="sessionId"
    :button-class="buttonClass"
  />
  <PreviewTextCopyButton
    :path="path"
    :content="content"
    :button-class="buttonClass"
  />
  <PreviewExportButton
    v-if="showExport"
    :path="path"
    :content="content"
    :filename="resolvedFilename"
    :project-id="projectId"
    :session-id="sessionId"
    :button-class="buttonClass"
  />
  <button
    v-if="showDownload"
    type="button"
    :class="buttonClass"
    :title="t('common.download')"
    :disabled="!path || downloading"
    @click="path && emit('download', path)"
  >
    <AtlasIcon name="i-download" size="sm" />
  </button>
</template>
