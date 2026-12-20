<script setup lang="ts">
import { computed, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import { t } from "@/i18n";
import { formatBytes } from "@/lib/formatNumber";

export type AtlasFileUploadStatus = "queued" | "uploading" | "success" | "error";

export type AtlasFileUploadItem = {
  id: string;
  name: string;
  size: number;
  type?: string;
  progress?: number;
  status?: AtlasFileUploadStatus;
  error?: string;
};

const props = withDefaults(
  defineProps<{
    items: AtlasFileUploadItem[];
    title?: string;
    description?: string;
    browseLabel?: string;
    disabled?: boolean;
    variant?: "default" | "centered";
    maxFiles?: number;
  }>(),
  {
    title: "",
    description: "",
    browseLabel: "",
    disabled: false,
    variant: "centered",
  },
);

const emit = defineEmits<{
  add: [files: File[]];
  remove: [id: string];
  retry: [id: string];
}>();

const inputRef = ref<HTMLInputElement | null>(null);
const dragging = ref(false);
let dragDepth = 0;

const heading = computed(() => props.title || t("files.uploadDropTitle"));
const hint = computed(() => props.description);
const browse = computed(() => props.browseLabel || t("files.uploadBrowse"));
const maxReached = computed(
  () => props.maxFiles !== undefined && props.items.length >= props.maxFiles,
);
const centered = computed(() => props.variant === "centered");

function statusOf(item: AtlasFileUploadItem): AtlasFileUploadStatus {
  return item.status ?? "queued";
}

function progressOf(item: AtlasFileUploadItem): number {
  const status = statusOf(item);
  if (status === "success") return 100;
  const value = item.progress;
  if (value === undefined || Number.isNaN(value)) return 0;
  return Math.max(0, Math.min(100, value));
}

function showProgress(item: AtlasFileUploadItem): boolean {
  const status = statusOf(item);
  return status === "uploading" || status === "success";
}

function kindLabel(item: AtlasFileUploadItem): string {
  const extension = item.name.includes(".") ? item.name.split(".").pop() : "";
  if (extension) return extension.toUpperCase();
  const subtype = item.type?.split("/").pop();
  return subtype ? subtype.toUpperCase() : "FILE";
}

function statusLabel(status: AtlasFileUploadStatus): string {
  if (status === "uploading") return t("files.uploadStatusUploading");
  if (status === "success") return t("files.uploadStatusSuccess");
  if (status === "error") return t("files.uploadStatusError");
  return t("files.uploadFileQueued");
}

function metaLine(item: AtlasFileUploadItem): string {
  const status = statusOf(item);
  const base = `${kindLabel(item)} · ${formatBytes(item.size)}`;
  if (status === "error" && item.error) return `${base} · ${item.error}`;
  return base;
}

function addFiles(incoming: File[]) {
  if (props.disabled || maxReached.value || !incoming.length) return;
  const room = props.maxFiles === undefined ? incoming.length : props.maxFiles - props.items.length;
  const files = incoming.slice(0, Math.max(0, room));
  if (files.length) emit("add", files);
}

function openPicker() {
  if (props.disabled || maxReached.value) return;
  inputRef.value?.click();
}

function onPicked(event: Event) {
  const input = event.target as HTMLInputElement;
  addFiles(Array.from(input.files || []));
  input.value = "";
}

function onDragEnter() {
  if (props.disabled || maxReached.value) return;
  dragDepth += 1;
  dragging.value = true;
}

function onDragOver() {
  if (props.disabled || maxReached.value) return;
  dragging.value = true;
}

function onDragLeave() {
  if (props.disabled || maxReached.value) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) dragging.value = false;
}

function onDrop(event: DragEvent) {
  if (props.disabled || maxReached.value) return;
  dragDepth = 0;
  dragging.value = false;
  addFiles(Array.from(event.dataTransfer?.files || []));
}
</script>

<template>
  <div class="atlas-file-upload" :class="{ 'is-centered': centered }">
    <input
      ref="inputRef"
      class="picker"
      type="file"
      multiple
      tabindex="-1"
      :aria-label="t('files.uploadFiles')"
      :disabled="disabled || maxReached"
      @change="onPicked"
    />
    <button
      type="button"
      class="dropzone"
      :class="{ 'is-centered': centered }"
      :data-dragging="dragging ? 'true' : 'false'"
      :disabled="disabled || maxReached"
      @click="openPicker"
      @dragenter.prevent="onDragEnter"
      @dragover.prevent="onDragOver"
      @dragleave.prevent="onDragLeave"
      @drop.prevent="onDrop"
    >
      <span class="drop-icon" aria-hidden="true">
        <AtlasIcon name="i-upload" />
      </span>
      <span class="drop-copy">
        <span class="drop-title">{{ maxReached ? t("files.uploadLimitTitle") : heading }}</span>
        <span v-if="maxReached || hint" class="drop-hint">{{
          maxReached
            ? t("files.uploadLimitHint", { count: items.length, max: maxFiles ?? items.length })
            : hint
        }}</span>
      </span>
      <span class="browse">{{ browse }}</span>
    </button>

    <TransitionGroup name="upload-row" tag="ul" class="queue">
      <li v-for="item in items" :key="item.id" class="row">
        <div class="row-main">
          <span class="leading">
            <FileTypeGlyph :filename="item.name" />
          </span>
          <div class="content">
            <div class="topline">
              <div class="name-block">
                <p class="name">{{ item.name }}</p>
                <p class="meta">{{ metaLine(item) }}</p>
              </div>
              <div class="actions">
                <Transition name="status-swap" mode="out-in">
                  <span :key="statusOf(item)" class="status" :data-status="statusOf(item)">
                    <span v-if="statusOf(item) === 'uploading'" class="spinner" />
                    <AtlasIcon v-else-if="statusOf(item) === 'success'" name="i-check" size="sm" />
                    <AtlasIcon v-else-if="statusOf(item) === 'error'" name="i-x" size="sm" />
                    <AtlasIcon v-else name="i-file" size="sm" />
                    <span class="sr-only">{{ statusLabel(statusOf(item)) }}</span>
                  </span>
                </Transition>
                <button
                  v-if="statusOf(item) === 'error'"
                  type="button"
                  class="icon-btn"
                  :aria-label="t('files.uploadRetry', { name: item.name })"
                  @click="emit('retry', item.id)"
                >
                  <AtlasIcon name="i-refresh" size="sm" />
                </button>
                <button
                  type="button"
                  class="icon-btn"
                  :aria-label="t('files.uploadRemove', { name: item.name })"
                  @click="emit('remove', item.id)"
                >
                  <AtlasIcon name="i-x" size="sm" />
                </button>
              </div>
            </div>
            <div
              v-if="showProgress(item)"
              class="track"
              role="progressbar"
              aria-valuemin="0"
              aria-valuemax="100"
              :aria-valuenow="Math.round(progressOf(item))"
              :aria-label="t('files.uploadProgressOf', { name: item.name })"
            >
              <div
                class="fill"
                :class="{ done: statusOf(item) === 'success' }"
                :style="{ transform: `scaleX(${progressOf(item) / 100})` }"
              />
            </div>
          </div>
        </div>
      </li>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.atlas-file-upload {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.picker {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
.dropzone {
  display: flex;
  align-items: center;
  gap: 16px;
  width: 100%;
  padding: 20px;
  border: 1px dashed var(--line-strong);
  border-radius: 24px;
  background: var(--bg);
  color: inherit;
  text-align: left;
  cursor: pointer;
  outline: none;
  transition:
    border-color 200ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 200ms cubic-bezier(0.22, 1, 0.36, 1);
}
.dropzone.is-centered {
  min-height: 224px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 28px;
  text-align: center;
}
.dropzone:hover {
  border-color: color-mix(in srgb, var(--ink) 40%, transparent);
}
.dropzone:focus-visible {
  box-shadow: var(--ring);
}
.dropzone:active:not(:disabled) {
  transform: scale(0.99);
}
.dropzone[data-dragging="true"] {
  border-color: var(--ink);
  border-style: dashed;
}
.dropzone:disabled {
  opacity: 0.55;
  pointer-events: none;
}
.drop-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 56px;
  height: 56px;
  border-radius: 20px;
  background: var(--surface-2);
  color: var(--ink);
  transition: transform 160ms cubic-bezier(0.22, 1, 0.36, 1);
}
.dropzone.is-centered .drop-icon {
  width: 64px;
  height: 64px;
  border-radius: 22px;
  border: 1px solid var(--line);
}
.dropzone[data-dragging="true"] .drop-icon {
  transform: translateY(-2px);
}
.drop-icon :deep(.ico) {
  width: 24px;
  height: 24px;
}
.dropzone.is-centered .drop-icon :deep(.ico) {
  width: 28px;
  height: 28px;
}
.drop-copy {
  min-width: 0;
  flex: 1;
}
.dropzone.is-centered .drop-copy {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  width: 100%;
  max-width: none;
  text-align: center;
}
.drop-title {
  display: block;
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}
.dropzone.is-centered .drop-title,
.dropzone.is-centered .drop-hint {
  width: 100%;
  text-align: center;
}
.dropzone.is-centered .drop-title {
  font-size: 16px;
}
.drop-hint {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.45;
  color: var(--muted);
}
.dropzone.is-centered .drop-hint {
  margin-top: 4px;
}
.browse {
  flex: none;
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 8px 14px;
  font-size: 12px;
  font-weight: 550;
  color: var(--ink);
  transition: background-color 150ms cubic-bezier(0.22, 1, 0.36, 1);
}
.dropzone.is-centered .browse {
  margin-top: 4px;
  padding: 8px 16px;
}
.dropzone:hover .browse {
  background: var(--surface-2);
}
.queue {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  width: 100%;
  margin: 0;
  padding: 0;
  list-style: none;
}
.queue:empty {
  display: none;
}
.row {
  position: relative;
  width: 100%;
  box-sizing: border-box;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--bg);
  padding: 12px;
}
.row-main {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
}
.leading {
  display: grid;
  place-items: center;
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--muted);
}
.content {
  flex: 1 1 0%;
  min-width: 0;
  width: 0;
}
.topline {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}
.name-block {
  flex: 1 1 auto;
  min-width: 0;
}
.name {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 550;
  color: var(--ink);
}
.meta {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
}
.status {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  color: var(--muted);
}
.status[data-status="uploading"] {
  color: var(--ink);
}
.status[data-status="success"] {
  color: var(--ok);
}
.status[data-status="error"] {
  color: var(--err);
}
.spinner {
  width: 16px;
  height: 16px;
  border: 1.5px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: atlas-upload-spin 0.7s linear infinite;
}
.icon-btn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color 150ms cubic-bezier(0.22, 1, 0.36, 1),
    color 150ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 150ms cubic-bezier(0.22, 1, 0.36, 1);
}
.icon-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}
.icon-btn:active {
  transform: scale(0.95);
}
.track {
  width: 100%;
  margin-top: 12px;
  height: 6px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--surface-2);
}
.fill {
  height: 100%;
  width: 100%;
  border-radius: inherit;
  background: var(--ink);
  transform-origin: left center;
  transition: transform 280ms cubic-bezier(0.22, 1, 0.36, 1);
}
.fill.done {
  background: var(--ok);
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
.upload-row-enter-active,
.upload-row-leave-active,
.upload-row-move {
  transition:
    opacity 220ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
}
.upload-row-enter-from {
  opacity: 0;
  transform: translateY(8px);
}
.upload-row-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}
.upload-row-leave-active {
  position: absolute;
  left: 0;
  right: 0;
}
.status-swap-enter-active,
.status-swap-leave-active {
  transition:
    opacity 160ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 160ms cubic-bezier(0.22, 1, 0.36, 1);
}
.status-swap-enter-from {
  opacity: 0;
  transform: translateY(4px);
}
.status-swap-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
@keyframes atlas-upload-spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .dropzone,
  .drop-icon,
  .browse,
  .icon-btn,
  .fill,
  .upload-row-enter-active,
  .upload-row-leave-active,
  .upload-row-move,
  .status-swap-enter-active,
  .status-swap-leave-active {
    transition: none;
  }
  .spinner {
    animation: none;
  }
  .dropzone:active:not(:disabled),
  .dropzone[data-dragging="true"] .drop-icon,
  .icon-btn:active {
    transform: none;
  }
}
</style>
