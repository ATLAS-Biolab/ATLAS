<template>
  <BaseDialog
    class="ntf-editor-dialog"
    :open="open"
    :title="editing ? t('admin.notifications.editTitle') : t('admin.notifications.createTitle')"
    size="lg"
    :dismissible="!saving && !uploading"
    @close="emit('close')"
  >
    <div class="editor-body">
      <input
        v-model="form.title"
        class="editor-title-input"
        type="text"
        maxlength="120"
        :placeholder="t('admin.notifications.fieldTitlePlaceholder')"
        :aria-label="t('admin.notifications.fieldTitle')"
      />

      <div class="editor-md-box">
        <div class="editor-toolbar">
          <button type="button" class="tb-btn" :title="t('admin.notifications.toolbarBold')" @click="wrapSelection('**', '**')">
            <strong>B</strong>
          </button>
          <button type="button" class="tb-btn" :title="t('admin.notifications.toolbarList')" @click="prefixLine('- ')">
            <AtlasIcon name="i-checklist" size="xs" />
          </button>
          <button type="button" class="tb-btn" :title="t('admin.notifications.toolbarCode')" @click="wrapSelection('`', '`')">
            <AtlasIcon name="i-code" size="xs" />
          </button>
          <button type="button" class="tb-btn" :title="t('admin.notifications.toolbarLink')" @click="wrapSelection('[', '](https://)')">
            <AtlasIcon name="i-link" size="xs" />
          </button>
        </div>
        <textarea
          ref="textareaRef"
          v-model="form.content"
          class="editor-textarea"
          rows="10"
          maxlength="10000"
          :placeholder="t('admin.notifications.fieldContentPlaceholder')"
          :aria-label="t('admin.notifications.fieldContent')"
        />
      </div>

      <div class="editor-image-block">
        <span class="field-label">{{ t("admin.notifications.fieldImage") }}</span>
        <div v-if="form.coverImageUrl" class="image-preview">
          <img :src="form.coverImageUrl" alt="" />
          <button
            type="button"
            class="image-remove"
            :title="t('admin.notifications.fieldImageRemove')"
            :aria-label="t('admin.notifications.fieldImageRemove')"
            @click="form.coverImageUrl = ''"
          >
            <AtlasIcon name="i-trash" size="xs" />
            <span>{{ t("admin.notifications.fieldImageRemove") }}</span>
          </button>
        </div>
        <label
          v-else
          class="image-dropzone"
          :class="{ dragging, uploading }"
          @dragover.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="onDrop"
        >
          <input
            ref="fileInputRef"
            type="file"
            accept="image/png,image/jpeg,image/webp,image/gif"
            hidden
            :disabled="uploading"
            @change="onFilePicked"
          />
          <AtlasIcon name="i-image" size="sm" />
          <span class="drop-title">
            {{ uploading ? t("admin.notifications.fieldImageUploading") : t("admin.notifications.fieldImageUpload") }}
          </span>
          <span class="drop-hint">{{ t("admin.notifications.fieldImageHint") }}</span>
        </label>
      </div>

      <div class="settings-strip">
        <label class="field">
          <span class="field-label">{{ t("admin.notifications.fieldCategory") }}</span>
          <AtlasSelect
            :model-value="form.category"
            :options="categoryOptions"
            @update:model-value="(v) => (form.category = v as NotificationCategory)"
          />
        </label>
        <label class="field">
          <span class="field-label">{{ t("admin.notifications.fieldExpireAt") }}</span>
          <input v-model="form.expireAt" class="atlas-input" type="datetime-local" />
        </label>
        <div v-if="!editing" class="field email-field">
          <label class="email-toggle">
            <input v-model="form.sendEmail" type="checkbox" class="atlas-check" />
            <span>{{ t("admin.notifications.sendEmail") }}</span>
          </label>
        </div>
      </div>

      <p v-if="errorMsg" class="err" role="alert">{{ errorMsg }}</p>
    </div>

    <template #footer>
      <button type="button" class="btn" :disabled="saving || uploading" @click="emit('close')">
        {{ t("common.cancel") }}
      </button>
      <button type="button" class="btn primary" :disabled="!canSubmit || saving || uploading" @click="submit">
        {{
          saving
            ? t("common.saving")
            : editing
              ? t("common.save")
              : t("admin.notifications.submitPublish")
        }}
      </button>
    </template>
  </BaseDialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import type {
  AdminNotification,
  AdminNotificationInput,
  NotificationCategory,
} from "@/composables/useAdminNotifications";
import { t } from "@/i18n";

const props = defineProps<{
  open: boolean;
  editing: AdminNotification | null;
  uploadImage: (file: File) => Promise<string>;
  saving: boolean;
  errorMsg: string;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: AdminNotificationInput];
  error: [message: string];
}>();

const CATEGORIES: NotificationCategory[] = [
  "announcement",
  "feature_update",
  "maintenance",
  "bugfix",
  "incident",
];
const categoryOptions = computed(() =>
  CATEGORIES.map((value) => ({ value, label: t(`admin.notifications.category.${value}`) })),
);

const form = ref({
  title: "",
  content: "",
  coverImageUrl: "",
  category: "announcement" as NotificationCategory,
  expireAt: "",
  sendEmail: false,
});

const textareaRef = ref<HTMLTextAreaElement | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const dragging = ref(false);
const uploading = ref(false);
let uploadSeq = 0;

const canSubmit = computed(() => Boolean(form.value.title.trim() && form.value.content.trim()));

function toLocalInput(value?: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function fromLocalInput(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

watch(
  () => [props.open, props.editing] as const,
  ([open, item]) => {
    uploadSeq += 1;
    uploading.value = false;
    if (!open) return;
    if (item) {
      form.value = {
        title: item.title,
        content: item.content,
        coverImageUrl: item.cover_image_url || "",
        category: item.category,
        expireAt: toLocalInput(item.expire_at),
        sendEmail: false,
      };
    } else {
      form.value = {
        title: "",
        content: "",
        coverImageUrl: "",
        category: "announcement",
        expireAt: "",
        sendEmail: false,
      };
    }
    dragging.value = false;
  },
  { immediate: true },
);

function wrapSelection(before: string, after: string) {
  const el = textareaRef.value;
  if (!el) return;
  const start = el.selectionStart ?? form.value.content.length;
  const end = el.selectionEnd ?? form.value.content.length;
  const selected = form.value.content.slice(start, end);
  form.value.content =
    form.value.content.slice(0, start) + before + selected + after + form.value.content.slice(end);
  void nextTick(() => {
    el.focus();
    const cursor = start + before.length + selected.length;
    el.setSelectionRange(start + before.length, cursor);
  });
}

function prefixLine(prefix: string) {
  const el = textareaRef.value;
  if (!el) return;
  const start = el.selectionStart ?? form.value.content.length;
  const lineStart = form.value.content.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
  form.value.content =
    form.value.content.slice(0, lineStart) + prefix + form.value.content.slice(lineStart);
  void nextTick(() => {
    el.focus();
    el.setSelectionRange(start + prefix.length, start + prefix.length);
  });
}

async function handleFile(file: File | undefined) {
  if (!file || uploading.value) return;
  const seq = ++uploadSeq;
  uploading.value = true;
  emit("error", "");
  try {
    const url = await props.uploadImage(file);
    if (seq === uploadSeq && props.open) form.value.coverImageUrl = url;
  } catch (exc) {
    if (seq === uploadSeq && props.open) {
      emit("error", exc instanceof Error ? exc.message : t("common.error.upload"));
    }
  } finally {
    if (seq === uploadSeq) uploading.value = false;
    if (fileInputRef.value) fileInputRef.value.value = "";
  }
}

function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement;
  void handleFile(input.files?.[0]);
}

function onDrop(event: DragEvent) {
  dragging.value = false;
  void handleFile(event.dataTransfer?.files?.[0]);
}

function submit() {
  if (!canSubmit.value || props.saving || uploading.value) return;
  const payload: AdminNotificationInput = {
    title: form.value.title.trim(),
    content: form.value.content,
    cover_image_url: form.value.coverImageUrl.trim() || null,
    category: form.value.category,
  };
  if (!props.editing) {
    payload.expire_at = fromLocalInput(form.value.expireAt);
    payload.send_email = form.value.sendEmail;
  } else if (form.value.expireAt !== toLocalInput(props.editing.expire_at)) {
    // 仅在管理员改动了到期时间时回传，避免 datetime-local 分钟精度截断或触发过期校验
    payload.expire_at = fromLocalInput(form.value.expireAt);
  }
  emit("submit", payload);
}
</script>

<style scoped>
.ntf-editor-dialog :deep(.dialog-lg) {
  width: min(760px, 94vw);
  max-height: 90vh;
}

.editor-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.editor-title-input {
  width: 100%;
  padding: 10px 2px 12px;
  border: 0;
  border-bottom: 1px solid var(--line);
  border-radius: 0;
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-size: 1.35rem;
  font-weight: 650;
  letter-spacing: -0.02em;
  outline: none;
  box-shadow: none;
  box-sizing: border-box;
  transition: border-color 0.15s ease;
}

.editor-title-input::placeholder,
.editor-textarea::placeholder {
  color: var(--muted-2, var(--muted));
  opacity: 0.72;
}

.editor-title-input:focus,
.editor-title-input:focus-visible {
  border-bottom-color: var(--line-strong, var(--muted));
  border-radius: 0;
  outline: none;
  box-shadow: none;
}

.editor-md-box {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--bg);
  overflow: hidden;
  transition: border-color 0.15s ease;
}

.editor-md-box:focus-within {
  border-color: var(--line-strong, var(--muted));
  box-shadow: none;
}

.editor-toolbar {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--line);
  background: var(--surface-2);
}

.tb-btn {
  display: grid;
  place-items: center;
  min-width: 28px;
  height: 26px;
  padding: 0 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 0.82rem;
  cursor: pointer;
}

.tb-btn:hover {
  background: var(--bg);
  color: var(--ink);
}

.editor-textarea {
  width: 100%;
  min-height: 220px;
  padding: 12px 14px;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-size: 0.92rem;
  line-height: 1.7;
  resize: vertical;
  outline: none;
  box-shadow: none;
  box-sizing: border-box;
}

.editor-textarea:focus,
.editor-textarea:focus-visible {
  border: 0;
  border-radius: 0;
  outline: none;
  box-shadow: none;
}

.editor-image-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.image-dropzone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 18px 16px;
  border: 1px dashed var(--line-strong, var(--line));
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--muted);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.image-dropzone:hover,
.image-dropzone.dragging {
  border-color: var(--ink);
  color: var(--ink);
}

.drop-title {
  font-size: 0.86rem;
  font-weight: 500;
  color: var(--ink-2);
}

.drop-hint {
  font-size: 0.76rem;
  color: var(--muted);
}

.image-preview {
  position: relative;
  border-radius: 12px;
  border: 1px solid var(--line);
  overflow: hidden;
  background: var(--surface-2);
}

.image-preview img {
  display: block;
  width: 100%;
  max-height: 240px;
  object-fit: cover;
}

.image-remove {
  position: absolute;
  top: 10px;
  right: 10px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 10px;
  border: 0;
  border-radius: 8px;
  background: rgb(0 0 0 / 68%);
  color: #fff;
  font: inherit;
  font-size: 0.76rem;
  cursor: pointer;
}

.image-remove:hover {
  background: rgb(0 0 0 / 85%);
}

.settings-strip {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  padding: 14px 16px;
  border-radius: 12px;
  background: var(--surface-2);
}

.settings-strip :deep(.atlas-input:focus),
.settings-strip :deep(.atlas-input:focus-visible) {
  outline: none;
  box-shadow: none;
}

.settings-strip :deep(.atlas-select-trigger) {
  background: var(--bg);
  border-color: var(--line);
}

.settings-strip :deep(.atlas-select-trigger:hover) {
  border-color: var(--line-strong, var(--ink-2));
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.field-label {
  font-size: 0.78rem;
  font-weight: 550;
  color: var(--ink-2);
}

.email-field {
  grid-column: 1 / -1;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}

.email-toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 0.86rem;
  font-weight: 550;
  color: var(--ink);
  cursor: pointer;
}

.err {
  margin: 0;
  font-size: 0.84rem;
  color: var(--err);
}

@media (max-width: 640px) {
  .settings-strip {
    grid-template-columns: 1fr;
  }
}
</style>
