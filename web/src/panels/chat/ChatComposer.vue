<template>
  <footer
    ref="composerFooterRef"
    class="composer"
    :class="{ 'composer--hero-empty': heroEmpty }"
  >
    <div class="composer-stack">
      <div
        v-if="dockPermissionAboveComposer"
        class="composer-card-dock"
        data-testid="composer-permission-dock"
      >
        <p
          v-if="turnOutcome && !hideProcess"
          class="turn-outcome"
          :data-tone="turnOutcome.tone"
          role="status"
        >
          <span>{{ t(`runtime.outcome.${turnOutcome.key}`) }}</span>
        </p>
        <PermissionBubble
          :request="pendingPermission"
          :queue-count="pendingPermissionCount"
          @respond="(ok, remember) => emit('permission', ok, remember)"
          @timeout="emit('permission-timeout')"
        />
      </div>
      <AgentTodoList class="composer-todo" :items="todos ?? []" />
      <QueuedMessagesDrawer
        v-if="queueEnabled"
        class="composer-queue"
        :items="queuedMessages ?? []"
        :querying="querying"
        :cancelling="cancelling"
        :busy-ids="queueBusyIds ?? []"
        @send="(id) => emit('queue-send', id)"
        @edit="(id, content) => emit('queue-edit', id, content)"
        @delete="(id) => emit('queue-delete', id)"
      />
      <div
        ref="composerRef"
        class="composer-box"
        :class="{ 'composer-box--drop': editor.dropActive.value }"
        @dragover="composerAttachments ? editor.onComposerDragOver($event) : undefined"
        @dragleave="composerAttachments ? editor.onComposerDragLeave() : undefined"
        @drop="composerAttachments ? editor.onComposerDrop($event) : undefined"
      >
        <ComposerMentionPicker
          v-if="composerExtras"
          ref="mentionPickerRef"
          :visible="editor.mentionOpen.value || editor.mentionArgOpen.value"
          :query="editor.mentionArgOpen.value ? editor.slashArgQuery.value : editor.mentionQuery.value"
          :project-id="projectId"
          :session-id="sessionId"
          :position="editor.composerMenuPosition.value"
          :lock-resource-kind="editor.mentionArgKind.value"
          :hide-filters="editor.mentionArgOpen.value"
          @select="
            editor.mentionArgOpen.value
              ? editor.onSlashMentionArg($event)
              : editor.onMentionSelect($event)
          "
          @close="editor.mentionArgOpen.value ? editor.closeSlash() : editor.closeMention()"
        />
        <ComposerSlashMenu
          v-if="composerExtras && editor.SLASH_COMMANDS_ENABLED"
          ref="slashMenuRef"
          :visible="editor.slashOpen.value"
          :query="editor.slashQuery.value"
          :position="editor.composerMenuPosition.value"
          :items="editor.slashArgItems.value"
          @select="editor.onSlashSelect"
          @close="editor.closeSlash"
        />
        <div
          v-if="
            (composerAttachments && editor.hasWorkspaceFiles.value) ||
            editor.hasChemAttachments.value
          "
          class="attachment-strip"
          :class="{ 'attachment-strip--divided': editor.hasChemAttachments.value }"
          @wheel="editor.onAttachmentStripWheel"
        >
          <div
            v-for="item in editor.chemAttachments.value"
            :key="item.path"
            class="attachment-chem"
            :title="item.summary ? `${item.label}\n${item.summary}` : item.label"
            data-testid="composer-chem-card"
          >
            <button
              type="button"
              class="attachment-chem-main"
              :aria-label="t('chat.composer.attachment.openStructure', { name: item.label })"
              @click="editor.onChemAttachmentClick(item)"
            >
              <img
                v-if="item.previewDataUrl"
                class="attachment-chem-img"
                :src="item.previewDataUrl"
                :alt="item.label"
              />
              <span v-else class="attachment-chem-fallback" aria-hidden="true">
                <AtlasIcon name="i-chem-draw" size="sm" class="attachment-chem-fallback-ico" />
                <span class="attachment-chem-fallback-name">{{ item.label }}</span>
              </span>
            </button>
            <button
              type="button"
              class="attachment-remove attachment-chem-remove"
              :aria-label="t('chat.composer.attachment.remove', { name: item.label })"
              @click="editor.removeChemAttachment(item.path)"
            >
              ×
            </button>
          </div>
          <template v-if="composerAttachments">
            <template v-for="item in editor.workspaceFiles.value" :key="item.key">
              <div
                v-if="item.kind === 'image' && item.previewUrl"
                class="attachment-chip"
                :class="`attachment-chip--${item.status}`"
                :title="item.error || item.path"
              >
                <button
                  type="button"
                  class="attachment-chip-main"
                  :disabled="item.status === 'uploading'"
                  :aria-label="
                    item.status === 'failed'
                      ? t('chat.composer.attachment.retry', { name: item.name })
                      : t('chat.composer.attachment.openFile', { name: item.name })
                  "
                  @click="editor.onWorkspaceFileChipClick(item)"
                >
                  <img class="attachment-thumb" :src="item.previewUrl" :alt="item.name" />
                  <span
                    v-if="item.status === 'uploading'"
                    class="attachment-state"
                    aria-hidden="true"
                  >
                    {{ item.progress }}%
                  </span>
                </button>
                <button
                  type="button"
                  class="attachment-remove"
                  :aria-label="
                    item.status === 'uploading'
                      ? t('chat.composer.attachment.cancelUpload', { name: item.name })
                      : t('chat.composer.attachment.remove', { name: item.name })
                  "
                  @click="editor.onRemoveWorkspaceFile(item.key)"
                >
                  ×
                </button>
              </div>
              <div
                v-else
                class="attachment-file"
                :class="`attachment-file--${item.status}`"
                :title="item.error || item.path"
              >
                <button
                  type="button"
                  class="attachment-file-main"
                  :disabled="item.status === 'uploading'"
                  :aria-label="
                    item.status === 'failed'
                      ? t('chat.composer.attachment.retry', { name: item.name })
                      : t('chat.composer.attachment.openFile', { name: item.name })
                  "
                  @click="editor.onWorkspaceFileChipClick(item)"
                >
                  <span class="attachment-file-icon" aria-hidden="true">
                    <FileTypeGlyph :filename="item.name" size="lg" />
                  </span>
                  <span class="attachment-file-meta">
                    <span class="attachment-file-name">
                      <span class="attachment-file-stem">{{
                        splitDisplayFilename(item.name).stem
                      }}</span
                      ><span
                        v-if="splitDisplayFilename(item.name).ext"
                        class="attachment-file-ext"
                        >{{ splitDisplayFilename(item.name).ext }}</span
                      >
                    </span>
                    <span v-if="item.status === 'uploading'" class="attachment-file-pct">
                      {{ item.progress }}%
                    </span>
                    <span v-else-if="item.size > 0" class="attachment-file-size">
                      {{ formatBytes(item.size) }}
                    </span>
                  </span>
                </button>
                <button
                  type="button"
                  class="attachment-file-remove"
                  :aria-label="
                    item.status === 'uploading'
                      ? t('chat.composer.attachment.cancelUpload', { name: item.name })
                      : t('chat.composer.attachment.remove', { name: item.name })
                  "
                  @click="editor.onRemoveWorkspaceFile(item.key)"
                >
                  ×
                </button>
                <span
                  v-if="item.status === 'uploading'"
                  class="attachment-file-bar"
                  aria-hidden="true"
                >
                  <span
                    class="attachment-file-bar-fill"
                    :style="{ width: `${Math.max(item.progress, 6)}%` }"
                  />
                </span>
              </div>
            </template>
          </template>
        </div>
        <div class="composer-field" @click="editor.onComposerFieldClick">
          <div
            ref="editorRef"
            class="composer-textarea"
            :class="{ 'is-empty': editor.editorEmpty.value }"
            role="textbox"
            aria-multiline="true"
            :contenteditable="historyLoading || reviewQuerying ? 'false' : 'true'"
            :aria-placeholder="editor.composerPlaceholder.value"
            :data-placeholder="editor.composerPlaceholder.value"
            @compositionstart="editor.onCompositionStart"
            @compositionend="editor.onCompositionEnd"
            @keydown="editor.onKeydown"
            @input="editor.onInput"
            @click="editor.onEditorClick"
            @keyup="editor.onKeyup"
            @blur="editor.rememberComposerCaret"
            @paste="editor.onComposerPaste"
            @cut="editor.onComposerCut"
          />
        </div>
        <div class="composer-bar">
          <div v-if="$slots['composer-left']" class="composer-bar-left">
            <slot name="composer-left" />
          </div>
          <div class="spacer" />
          <div class="composer-tools">
            <DraftEnhancementButton
              v-if="
                composerExtras &&
                (editor.canEnhanceDraft.value ||
                  editor.draftEnhancement.loading.value ||
                  editor.draftEnhancement.undoState.value)
              "
              :loading="editor.draftEnhancement.loading.value"
              :can-restore="Boolean(editor.draftEnhancement.undoState.value)"
              :disabled="
                historyLoading ||
                querying ||
                editingUser ||
                editor.composerComposing.value ||
                (!editor.canEnhanceDraft.value && !editor.draftEnhancement.undoState.value)
              "
              @enhance="editor.draftEnhancement.enhance"
              @restore="editor.draftEnhancement.undo"
              @cancel="editor.draftEnhancement.dismiss"
            />
            <slot name="composer-toolbar" />
            <template v-if="composerAttachments">
              <input
                ref="fileInputRef"
                type="file"
                class="attachment-input"
                multiple
                @change="editor.onAttachmentPick"
              />
              <button
                type="button"
                class="action-btn action-btn--ghost"
                :title="t('chat.composer.attachment.add')"
                :aria-label="t('chat.composer.attachment.add')"
                :disabled="historyLoading"
                @click="editor.openAttachmentPicker"
              >
                <AtlasIcon name="i-attach" class="action-ic action-ic--attach" />
              </button>
            </template>
            <button
              type="button"
              class="action-btn"
              :class="{ 'action-btn--busy': showStopButton && !cancelling }"
              :title="
                showStopButton
                  ? cancelling
                    ? t('chat.composer.stopping')
                    : t('chat.composer.stop')
                  : canQueueSubmit
                    ? t('chat.composer.queue.enqueue')
                    : t('chat.composer.send')
              "
              :aria-label="
                showStopButton
                  ? cancelling
                    ? t('chat.composer.stopping')
                    : t('chat.composer.stop')
                  : canQueueSubmit
                    ? t('chat.composer.queue.enqueue')
                    : t('chat.composer.send')
              "
              :disabled="
                historyLoading ||
                reviewQuerying ||
                waitingForAssistantChoice ||
                (showStopButton && cancelling) ||
                (!showStopButton && (editingUser || !editor.canSend.value))
              "
              @click="showStopButton ? emit('cancel') : editor.submit()"
            >
              <svg
                v-if="showStopButton"
                class="action-ic"
                viewBox="0 0 24 24"
                fill="currentColor"
                aria-hidden="true"
              >
                <rect x="5" y="5" width="14" height="14" rx="2" />
              </svg>
              <AtlasIcon v-else name="i-paper-plane" class="action-ic action-ic--send" />
            </button>
          </div>
        </div>
      </div>
    </div>
  </footer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { t } from "@/i18n";
import AgentTodoList from "@/components/AgentTodoList.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import ComposerMentionPicker from "@/components/ComposerMentionPicker.vue";
import ComposerSlashMenu, { type SlashCommand } from "@/components/ComposerSlashMenu.vue";
import DraftEnhancementButton from "@/components/DraftEnhancementButton.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import PermissionBubble from "@/components/PermissionBubble.vue";
import type { ComposerContext } from "@/composables/useComposerContext";
import type { WorkspaceAttachmentRef } from "@/composables/useComposerWorkspaceFiles";
import type { TodoItem } from "@/composables/useTodos";
import { useToast, type ToastVariant } from "@/composables/useToast";
import { splitDisplayFilename } from "@/lib/fileTypeIcon";
import { formatBytes } from "@/lib/formatNumber";
import { MAX_QUEUED_MESSAGES } from "@/lib/sessionCommands";
import type { PermissionRemember, PermissionRequestPayload } from "@/types/message";
import type { QueuedMessageItem } from "@/types/stream";
import QueuedMessagesDrawer from "./QueuedMessagesDrawer.vue";
import { useComposerEditor } from "./useComposerEditor";

const props = withDefaults(
  defineProps<{
    modelValue: string;
    projectId?: string | null;
    sessionId?: string | null;
    composerHint?: string;
    composerExtras?: boolean;
    composerAttachments?: boolean;
    placeholder?: string;
    historyLoading?: boolean;
    querying?: boolean;
    cancelling?: boolean;
    readonly?: boolean;
    hideProcess?: boolean;
    reviewQuerying?: boolean;
    editingUser?: boolean;
    waitingForAssistantChoice?: boolean;
    heroEmpty?: boolean;
    dockPermissionAboveComposer?: boolean;
    pendingPermission: PermissionRequestPayload | null;
    pendingPermissionCount?: number;
    turnOutcome?: { tone: string; key: string } | null;
    todos?: TodoItem[];
    queueEnabled?: boolean;
    queuedMessages?: QueuedMessageItem[];
    queueBusyIds?: string[];
    hasOpenChemFileListener?: boolean;
  }>(),
  {
    composerExtras: true,
    composerAttachments: true,
    placeholder: "",
    historyLoading: false,
    querying: false,
    cancelling: false,
    readonly: false,
    hideProcess: false,
    reviewQuerying: false,
    editingUser: false,
    waitingForAssistantChoice: false,
    heroEmpty: false,
    dockPermissionAboveComposer: false,
    pendingPermissionCount: 1,
    turnOutcome: null,
    queueEnabled: false,
    hasOpenChemFileListener: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: string];
  send: [context: ComposerContext, attachments: WorkspaceAttachmentRef[], text?: string];
  cancel: [];
  permission: [decision: boolean, remember: PermissionRemember];
  "permission-timeout": [];
  "slash-command": [command: SlashCommand];
  "open-file": [path: string];
  "open-chem-file": [path: string];
  "workspace-file-uploaded": [path: string];
  "queue-send": [itemId: string];
  "queue-edit": [itemId: string, content: string];
  "queue-delete": [itemId: string];
}>();

const editorRef = ref<HTMLElement | null>(null);
const composerRef = ref<HTMLElement | null>(null);
const composerFooterRef = ref<HTMLElement | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const mentionPickerRef = ref<InstanceType<typeof ComposerMentionPicker> | null>(null);
const slashMenuRef = ref<InstanceType<typeof ComposerSlashMenu> | null>(null);

const queueFull = computed(
  () => props.queueEnabled && (props.queuedMessages?.length ?? 0) >= MAX_QUEUED_MESSAGES,
);

const toast = useToast();
function showNotice(variant: ToastVariant, message: string) {
  const trimmed = message.trim();
  if (!trimmed) return;
  for (const item of [...toast.items]) {
    if (item.variant === variant && item.title === trimmed) {
      toast.dismiss(item.id);
    }
  }
  toast.push(variant, trimmed);
}

const editor = useComposerEditor({
  modelValue: computed(() => props.modelValue),
  projectId: computed(() => props.projectId),
  sessionId: computed(() => props.sessionId),
  placeholder: computed(() => props.placeholder),
  historyLoading: computed(() => props.historyLoading),
  querying: computed(() => props.querying),
  cancelling: computed(() => props.cancelling),
  queueEnabled: computed(() => props.queueEnabled),
  queueFull,
  readonly: computed(() => props.readonly),
  reviewQuerying: computed(() => props.reviewQuerying),
  editingUser: computed(() => props.editingUser),
  waitingForAssistantChoice: computed(() => props.waitingForAssistantChoice),
  composerAttachments: computed(() => props.composerAttachments),
  hasOpenChemFileListener: computed(() => props.hasOpenChemFileListener),
  editorRef,
  composerRef,
  fileInputRef,
  mentionPickerRef,
  slashMenuRef,
  onModelValue: (v) => emit("update:modelValue", v),
  onSend: (ctx, attachments, text) => emit("send", ctx, attachments, text),
  onSlashCommand: (cmd) => emit("slash-command", cmd),
  onOpenFile: (path) => emit("open-file", path),
  onOpenChemFile: (path) => emit("open-chem-file", path),
  onWorkspaceFileUploaded: (path) => emit("workspace-file-uploaded", path),
  onNotice: showNotice,
});

watch(editor.draftEnhancement.error, (message) => {
  if (message) showNotice("danger", message);
});

watch(
  () => props.composerHint,
  (message) => {
    if (message) showNotice("warning", message);
  },
  { immediate: true },
);

const canQueueSubmit = computed(
  () =>
    props.queueEnabled &&
    props.querying &&
    !props.waitingForAssistantChoice &&
    !props.cancelling &&
    !props.editingUser &&
    !props.reviewQuerying &&
    !props.historyLoading &&
    !queueFull.value &&
    editor.canSend.value,
);

const showStopButton = computed(
  () => props.querying && !props.waitingForAssistantChoice && !canQueueSubmit.value,
);

defineExpose({
  appendDraftText: editor.appendDraftText,
  resetForSessionSwitch: editor.resetForSessionSwitch,
  getFooterEl: () => composerFooterRef.value,
});
</script>

<style scoped src="./chatComposer.css"></style>
