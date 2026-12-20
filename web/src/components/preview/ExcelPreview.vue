<template>
  <div class="excel-preview">
    <p v-if="error" class="error">{{ error }}</p>
    <template v-else>
      <VueOfficeExcel
        v-if="src"
        class="excel-embed"
        :src="src"
        @rendered="onReady"
        @error="onError"
      />
      <PreviewLoading v-if="showSkeleton" class="preview-pending" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import { t } from "@/i18n";
import VueOfficeExcel from "@vue-office/excel";
import "@vue-office/excel/lib/index.css";

const props = withDefaults(
  defineProps<{
    src: ArrayBuffer | Blob | string | null;
    /** 父级还在取地址时为 true。表格解析由组件自己盖住。 */
    busy?: boolean;
  }>(),
  { busy: false },
);

const error = ref("");
const ready = ref(false);
const showSkeleton = computed(() => props.busy || (Boolean(props.src) && !ready.value));

function onReady() {
  ready.value = true;
}

function onError() {
  // 换文件时 src 会先被清空，库会因此抛错；那一次不是加载失败。
  if (!props.src || props.busy) return;
  error.value = t("preview.excelFailed");
  ready.value = false;
}

watch(
  () => props.src,
  () => {
    error.value = "";
    ready.value = false;
  },
);
</script>

<style scoped>
.excel-preview {
  position: relative;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
}
.preview-pending {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.excel-embed {
  flex: 1;
  min-height: 0;
  height: 100%;
}
.error {
  color: var(--atlas-danger);
  padding: 22px;
}
</style>
