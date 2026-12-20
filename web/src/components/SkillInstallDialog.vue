<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { t } from "@/i18n";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { useSkills } from "@/composables/useSkills";

const props = defineProps<{
  open: boolean;
  /** Admin console: install to the platform layer. Portal install is always personal. */
  platformOnly?: boolean;
  /** Admin console: install/overwrite a private agent-only skill package. */
  agentOnly?: boolean;
  /** Admin console: explicitly overwrite this existing skill package (platform or agent). */
  targetPlatformSkill?: { skill_id: string; name: string; version?: string } | null;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "installed", payload?: { unchanged?: boolean; version?: string; name?: string }): void;
}>();

const {
  installFromFile,
  uploadPlatformSkill,
  overwritePlatformSkillPackage,
  uploadAdminAgentSkill,
  overwriteAdminAgentSkill,
} = useSkills();

const selectedFile = ref<File | null>(null);
const overwrite = ref(false);
const installing = ref(false);
const error = ref("");
const isDragging = ref(false);

const isPlatform = computed(() =>
  Boolean(props.platformOnly || props.agentOnly || props.targetPlatformSkill),
);
const isTargetedOverwrite = computed(() => Boolean(props.targetPlatformSkill));

function isAllowedFile(name: string): boolean {
  const lower = name.toLowerCase();
  if (isPlatform.value) return lower.endsWith(".zip");
  return lower.endsWith(".md") || lower.endsWith(".markdown") || lower.endsWith(".zip");
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      resetForm();
    }
  },
);

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  if (input.files && input.files.length > 0) {
    const file = input.files[0];
    if (isAllowedFile(file.name)) {
      selectedFile.value = file;
      error.value = "";
    } else {
      selectedFile.value = null;
      error.value = t(
        isPlatform.value
          ? "portal.skills.unsupportedPlatformFileType"
          : "portal.skills.unsupportedFileType",
      );
    }
  }
}

function onDrop(event: DragEvent) {
  isDragging.value = false;
  if (event.dataTransfer?.files && event.dataTransfer.files.length > 0) {
    const file = event.dataTransfer.files[0];
    if (isAllowedFile(file.name)) {
      selectedFile.value = file;
      error.value = "";
    } else {
      error.value = t(
        isPlatform.value
          ? "portal.skills.unsupportedPlatformFileType"
          : "portal.skills.unsupportedFileType",
      );
    }
  }
}

function onDragOver() {
  isDragging.value = true;
}

function onDragLeave() {
  isDragging.value = false;
}

function clearFile() {
  selectedFile.value = null;
}

function resetForm() {
  selectedFile.value = null;
  overwrite.value = false;
  error.value = "";
}

async function submit() {
  if (!selectedFile.value) {
    error.value = t("portal.skills.selectFileFirst");
    return;
  }

  installing.value = true;
  error.value = "";

  try {
    let result: { unchanged?: boolean; version?: string; name?: string } | undefined;
    if (props.agentOnly) {
      const res = props.targetPlatformSkill
        ? await overwriteAdminAgentSkill(props.targetPlatformSkill.skill_id, selectedFile.value)
        : await uploadAdminAgentSkill(selectedFile.value, { overwrite: overwrite.value });
      result = {
        version: res.skill.version,
        name: res.skill.name || res.skill.skill_id,
      };
    } else if (props.targetPlatformSkill) {
      result = await overwritePlatformSkillPackage(
        props.targetPlatformSkill.skill_id,
        selectedFile.value,
      );
    } else if (isPlatform.value) {
      result = await uploadPlatformSkill(selectedFile.value, overwrite.value);
    } else {
      await installFromFile(selectedFile.value, overwrite.value);
    }
    resetForm();
    emit("installed", result);
    emit("close");
  } catch (exc) {
    error.value =
      exc instanceof Error && exc.message ? exc.message : t("common.error.install");
  } finally {
    installing.value = false;
  }
}

function onClose() {
  if (!installing.value) {
    resetForm();
    emit("close");
  }
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
</script>

<template>
  <BaseDialog
    :open="props.open"
    :title="
      isTargetedOverwrite
        ? t('admin.skills.overwriteUploadTitle', {
            name: props.targetPlatformSkill?.name || props.targetPlatformSkill?.skill_id || '',
          })
        : t('portal.skills.installTitle')
    "
    :description="
      isTargetedOverwrite
        ? t('admin.skills.overwriteUploadHint', {
            id: props.targetPlatformSkill?.skill_id || '',
            version: props.targetPlatformSkill?.version || '—',
          })
        : undefined
    "
    size="md"
    @close="onClose"
  >
    <form id="skill-install-form" class="install-form" @submit.prevent="submit">
      <div class="file-upload-area">
        <div
          v-if="!selectedFile"
          class="drop-zone"
          :class="{ active: isDragging }"
          @dragover.prevent="onDragOver"
          @dragleave.prevent="onDragLeave"
          @drop.prevent="onDrop"
          @click="($refs.fileInput as HTMLInputElement).click()"
        >
          <div class="drop-zone-content">
            <AtlasIcon name="i-file" size="lg" class="upload-icon" />
            <p class="drop-title">{{ t("portal.skills.dropOrClick") }}</p>
            <span class="hint">{{
              isPlatform ? t("portal.skills.supportedPlatformTypes") : t("portal.skills.supportedTypes")
            }}</span>
          </div>
        </div>
        <input
          ref="fileInput"
          type="file"
          :accept="isPlatform ? '.zip' : '.md,.markdown,.zip'"
          class="hidden-input"
          @change="onFileChange"
        />
        <div v-if="selectedFile" class="file-info">
          <div class="file-info-left">
            <span class="file-name">{{ selectedFile.name }}</span>
            <span class="file-size">{{ formatSize(selectedFile.size) }}</span>
          </div>
          <button type="button" class="atlas-btn atlas-btn-ghost atlas-btn-sm" @click="clearFile">
            {{ t("common.remove") }}
          </button>
        </div>
      </div>

      <section class="install-requirements" :aria-label="t('portal.skills.installReqTitle')">
        <h4 class="install-req-title">{{ t("portal.skills.installReqTitle") }}</h4>
        <ul class="install-req-list">
          <li>
            {{
              isPlatform
                ? t("portal.skills.installReqPlatformFormat")
                : t("portal.skills.installReqPersonalFormat")
            }}
          </li>
          <li>{{ t("portal.skills.installReqCompanions") }}</li>
          <li>{{ t("portal.skills.installReqFrontmatter") }}</li>
        </ul>
      </section>

      <label v-if="!isTargetedOverwrite" class="overwrite-checkbox">
        <input v-model="overwrite" type="checkbox" class="atlas-check" :disabled="installing" />
        {{ t("portal.skills.installOverwrite") }}
      </label>

      <p v-if="error" class="error-msg">{{ error }}</p>
    </form>
    <template #footer>
      <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="installing" @click="onClose">
        {{ t("common.cancel") }}
      </button>
      <button
        type="submit"
        form="skill-install-form"
        class="atlas-btn atlas-btn-primary"
        :disabled="installing || !selectedFile"
      >
        {{ installing ? t("portal.skills.installing") : t("portal.skills.installButton") }}
      </button>
    </template>
  </BaseDialog>
</template>

<style scoped>
.install-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.file-upload-area {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.drop-zone {
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1.5px dashed var(--line-strong, var(--line, #4444));
  border-radius: 14px;
  background: var(--surface, transparent);
  padding: 32px 20px;
  cursor: pointer;
  transition: border-color 0.18s ease, background 0.18s ease;
}

.drop-zone:hover,
.drop-zone.active {
  border-color: var(--blue, #2f5bea);
  background: var(--blue-soft, #1e3a5f22);
}

.drop-zone-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  color: var(--muted, #999);
  text-align: center;
}

.drop-title {
  margin: 0;
  font-size: 14px;
  font-weight: 520;
  color: var(--ink);
}

.upload-icon {
  opacity: 0.42;
  margin-bottom: 4px;
}

.hint {
  font-size: 12px;
  color: var(--muted-2, var(--muted));
}

.hidden-input {
  display: none;
}

.file-info {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--line, #3333);
  border-radius: 10px;
  background: var(--surface-2, #1a1a1a22);
}

.file-info-left {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.file-name {
  font-size: 13px;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-size {
  font-size: 11px;
  color: var(--muted, #999);
}

.install-requirements {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 2px 2px 0;
}

.install-req-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.install-req-list {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--muted);
}

.overwrite-checkbox {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--muted, #999);
  cursor: pointer;
}

.error-msg {
  margin: 0;
  font-size: 13px;
  color: var(--danger, var(--err, #ef4444));
}
</style>
