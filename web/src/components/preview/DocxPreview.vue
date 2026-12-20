<template>
  <div class="docx-preview">
    <p v-if="error" class="error">{{ error }}</p>
    <div v-show="!error" ref="hostRef" class="docx-host" />
    <PreviewLoading v-if="showSkeleton" class="preview-pending" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { renderAsync } from "docx-preview";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import { t } from "@/i18n";

const props = withDefaults(
  defineProps<{
    data: ArrayBuffer | null;
    /** 父级还在下载整文件时为 true。排版由组件自己盖住。 */
    busy?: boolean;
  }>(),
  { busy: false },
);

const hostRef = ref<HTMLElement | null>(null);
const error = ref("");
const rendering = ref(false);
let renderSeq = 0;

const showSkeleton = computed(() => !error.value && (props.busy || rendering.value));

async function renderDocx() {
  const seq = ++renderSeq;
  error.value = "";
  if (!props.data) {
    if (seq === renderSeq) rendering.value = false;
    return;
  }
  rendering.value = true;
  try {
    await nextTick();
    if (seq !== renderSeq) return;
    const host = hostRef.value;
    if (!host) return;
    host.innerHTML = "";
    await renderAsync(props.data, host, undefined, {
      inWrapper: true,
      ignoreWidth: false,
      breakPages: true,
      renderHeaders: true,
      renderFooters: true,
      useBase64URL: true,
    });
  } catch (exc) {
    if (seq !== renderSeq) return;
    error.value = exc instanceof Error ? exc.message : t("preview.docxFailed");
    if (hostRef.value) hostRef.value.innerHTML = "";
  } finally {
    if (seq === renderSeq) rendering.value = false;
  }
}

onMounted(() => {
  void renderDocx();
});

watch(
  () => props.data,
  () => {
    void renderDocx();
  },
);

onBeforeUnmount(() => {
  if (hostRef.value) hostRef.value.innerHTML = "";
});
</script>

<style scoped>
.docx-preview {
  position: relative;
  min-height: 0;
  height: 100%;
  overflow: auto;
  user-select: text;
}
.preview-pending {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.docx-host {
  min-height: 100%;
}
.docx-host :deep(.docx-wrapper) {
  background: var(--surface-2, #f4f5f7);
  padding: 16px 0;
}
.docx-host :deep(.docx-wrapper > section.docx) {
  background: #fff;
  box-shadow: 0 1px 3px rgb(0 0 0 / 12%);
  margin: 0 auto 16px;
}
.error {
  color: var(--atlas-danger);
  padding: 22px;
}
</style>
