<template>
  <Teleport to="body">
    <article v-if="open && items.length" class="upload-tray" role="status" :aria-label="title">
      <header>
        <span>{{ title }}</span>
        <span class="upload-tray__aside">
          <button v-if="uploading" type="button" class="upload-tray__text" :disabled="cancelling" @click="emit('cancel')">
            {{ cancelling ? t("files.cancellingUpload") : t("common.cancel") }}
          </button>
          <button v-else type="button" class="upload-tray__text" @click="emit('close')">
            {{ t("common.close") }}
          </button>
          <em>{{ percent }}%</em>
        </span>
      </header>
      <div class="upload-tray__bar" :aria-label="t('files.uploadProgress')">
        <b :style="{ width: `${percent}%` }" />
      </div>
      <ul>
        <li v-for="item in items" :key="item.key">
          <span :class="markClass(item.status)" aria-hidden="true">{{ mark(item.status) }}</span>
          <span class="upload-tray__name" :title="item.name">{{ item.name }}</span>
          <button
            v-if="item.status === 'failed' || item.status === 'paused'"
            type="button"
            class="upload-tray__status"
            :class="markClass(item.status)"
            :title="item.error"
            :disabled="uploading"
            @click="emit('retry')"
          >
            {{ item.status === "failed" ? t("files.uploadFileFailed") : t("files.uploadFilePaused") }}
          </button>
          <span v-else class="upload-tray__status" :class="markClass(item.status)">
            {{ statusText(item) }}
          </span>
        </li>
      </ul>
    </article>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { t } from "@/i18n";

export type UploadTrayStatus = "queued" | "uploading" | "done" | "failed" | "paused";

export interface UploadTrayItem {
  key: string;
  name: string;
  status: UploadTrayStatus;
  progress: number;
  error?: string;
}

const props = defineProps<{
  open: boolean;
  items: UploadTrayItem[];
  uploading: boolean;
  cancelling: boolean;
}>();

const emit = defineEmits<{
  cancel: [];
  retry: [];
  close: [];
}>();

const active = computed(() => props.items.find((item) => item.status === "uploading") ?? null);
const doneCount = computed(() => props.items.filter((item) => item.status === "done").length);
const failed = computed(() => props.items.some((item) => item.status === "failed"));
const paused = computed(() => props.items.some((item) => item.status === "paused"));

const title = computed(() => {
  if (props.uploading && active.value) {
    const index = props.items.indexOf(active.value) + 1;
    return t("files.uploadTrayActive", { index, total: props.items.length });
  }
  if (doneCount.value === props.items.length) return t("files.uploadTrayDone");
  if (failed.value) return t("files.uploadTrayFailed");
  if (paused.value) return t("files.uploadTrayPaused");
  return t("files.uploadTrayActive", { index: doneCount.value, total: props.items.length });
});

const percent = computed(() => {
  if (active.value) return active.value.progress;
  if (!props.items.length) return 0;
  if (doneCount.value === props.items.length) return 100;
  return Math.round((doneCount.value / props.items.length) * 100);
});

function mark(status: UploadTrayStatus): string {
  if (status === "done") return "✓";
  if (status === "failed" || status === "paused") return "!";
  return "↑";
}

function markClass(status: UploadTrayStatus): string {
  if (status === "done") return "is-ok";
  if (status === "failed") return "is-bad";
  if (status === "paused") return "is-paused";
  return "is-run";
}

function statusText(item: UploadTrayItem): string {
  if (item.status === "done") return t("files.uploadFileDone");
  if (item.status === "uploading") return `${item.progress}%`;
  return t("files.uploadFileQueued");
}
</script>

<style scoped>
.upload-tray {
  position: fixed;
  z-index: 70;
  right: 16px;
  bottom: 16px;
  width: min(340px, calc(100vw - 32px));
  background: var(--overlay-bg, var(--bg, #fff));
  color: var(--ink, #18181b);
  border: 1px solid var(--overlay-line, var(--line, #e4e4e7));
  border-radius: 14px;
  box-shadow: 0 16px 40px -12px rgba(0, 0, 0, 0.18);
  overflow: hidden;
}
.upload-tray header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 14px 8px;
  font-weight: 600;
  font-size: 13.5px;
}
.upload-tray header span:first-child {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.upload-tray__aside {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.upload-tray header em {
  font-style: normal;
  color: var(--muted, #71717a);
  font-weight: 500;
}
.upload-tray__text {
  border: 0;
  background: transparent;
  color: var(--muted, #71717a);
  font: inherit;
  font-weight: 500;
  font-size: 13px;
  cursor: pointer;
  padding: 0;
}
.upload-tray__text:disabled {
  cursor: default;
  opacity: 0.6;
}
.upload-tray__bar {
  height: 3px;
  margin: 0 14px 8px;
  background: var(--overlay-hover, var(--line, #e4e4e7));
  border-radius: 99px;
  overflow: hidden;
}
.upload-tray__bar b {
  display: block;
  height: 100%;
  background: #2563eb;
  transition: width 0.15s ease;
}
.upload-tray ul {
  list-style: none;
  margin: 0;
  padding: 0 8px 8px;
  max-height: 240px;
  overflow: auto;
}
.upload-tray li {
  display: grid;
  grid-template-columns: 14px 1fr auto;
  gap: 8px;
  align-items: center;
  padding: 7px 6px;
  font-size: 13px;
}
.upload-tray__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.upload-tray__status {
  border: 0;
  background: transparent;
  font: inherit;
  font-size: 13px;
  padding: 0;
  text-align: end;
}
button.upload-tray__status {
  cursor: pointer;
}
button.upload-tray__status:disabled {
  cursor: default;
}
.is-ok { color: #15803d; }
.is-run { color: var(--muted, #71717a); }
.is-paused { color: #b45309; }
.is-bad { color: #b91c1c; }
@media (prefers-reduced-motion: reduce) {
  .upload-tray__bar b { transition: none; }
}
</style>
