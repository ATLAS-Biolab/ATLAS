<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { shikiLangFromPath } from "@/lib/codeLanguage";
import { t } from "@/i18n";
import { extensionFromPath } from "@/lib/previewKind";
import { highlightCodeToHtml } from "@/lib/shikiHighlighter";
import { TEXT_HIGHLIGHT_MAX_CHARS } from "@/lib/workspaceText";

const props = defineProps<{
  path: string | null;
  content: string;
}>();

const html = ref("");
const error = ref("");
let requestSeq = 0;

const prettyContent = computed(() => {
  const text = props.content || "";
  const ext = extensionFromPath(props.path);
  if (ext === "json" && text.length <= TEXT_HIGHLIGHT_MAX_CHARS) {
    try {
      return JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      return text;
    }
  }
  return text;
});

const lang = computed(() => shikiLangFromPath(props.path));

async function render() {
  const seq = ++requestSeq;
  const code = prettyContent.value;
  if (!code || code.length > TEXT_HIGHLIGHT_MAX_CHARS) {
    html.value = "";
    error.value = "";
    return;
  }
  error.value = "";
  try {
    const next = await highlightCodeToHtml(code, lang.value);
    if (seq !== requestSeq) return;
    html.value = next;
  } catch (exc) {
    if (seq !== requestSeq) return;
    error.value = exc instanceof Error ? exc.message : t("preview.highlightFailed");
    html.value = "";
  }
}

watch(
  () => [props.path, props.content] as const,
  () => {
    void render();
  },
  { immediate: true },
);
</script>

<template>
  <div class="code-preview">
    <p v-if="error && !html" class="code-status error">{{ error }}</p>
    <div v-if="html" class="code-shiki" v-html="html" />
    <pre v-else>{{ prettyContent }}</pre>
  </div>
</template>

<style scoped>
.code-preview {
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow: auto;
  background: var(--bg, #fff);
  user-select: text;
  cursor: text;
}

.code-status {
  margin: 0;
  padding: 16px 18px;
  font-size: 13px;
  color: var(--muted, #6b7079);
}

.code-status.error {
  color: var(--err, #cf4034);
}

.code-preview pre,
.code-shiki :deep(pre) {
  margin: 0;
  padding: 16px 18px;
  min-width: min-content;
  white-space: pre;
  line-height: 1.5;
  font-size: 0.85rem;
  font-family: var(--mono, var(--atlas-font-mono, ui-monospace, monospace));
  background: transparent !important;
}

.code-shiki :deep(.shiki) {
  background: transparent !important;
}
</style>
