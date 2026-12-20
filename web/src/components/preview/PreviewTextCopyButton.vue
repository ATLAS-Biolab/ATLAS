<script setup lang="ts">
import { computed, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { extensionFromPath, previewKindFromPath } from "@/lib/previewKind";
import { copyTextToClipboard } from "@/utils/clipboard";

const props = withDefaults(
  defineProps<{
    path?: string | null;
    content?: string;
    buttonClass?: string;
  }>(),
  {
    path: null,
    content: "",
    buttonClass: "",
  },
);

const copied = ref(false);
let copiedTimer: number | undefined;

const visible = computed(
  () => Boolean(props.path) && previewKindFromPath(props.path) === "text",
);

const prettyText = computed(() => {
  const text = props.content || "";
  const ext = extensionFromPath(props.path);
  if (ext === "json") {
    try {
      return JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      return text;
    }
  }
  return text;
});

async function copyText() {
  if (!visible.value || !prettyText.value) return;
  const ok = await copyTextToClipboard(prettyText.value);
  if (!ok) return;
  copied.value = true;
  if (copiedTimer) window.clearTimeout(copiedTimer);
  copiedTimer = window.setTimeout(() => {
    copied.value = false;
  }, 1200);
}
</script>

<template>
  <button
    v-if="visible"
    type="button"
    :class="buttonClass"
    :title="copied ? t('common.copied') : t('common.copy')"
    :disabled="!content"
    @click="copyText"
  >
    <AtlasIcon :name="copied ? 'i-check' : 'i-copy'" size="sm" />
  </button>
</template>
