<template>
  <ReviewChatHost>
    <slot name="overlay" />
    <ChatPanel
      v-show="!overlayOpen"
      :class="chatClass"
      :model-value="session.input.value"
      :hide-head="hideHead"
      message-nav-variant="rail"
      :messages="session.chat.messages"
      :pending-permission="session.pendingPermission.value"
      :pending-permission-count="session.pendingPermissions.value.length"
      :composer-hint="session.composerHint.value"
      :welcome-message="welcomeMessage"
      :querying="session.chat.querying"
      :cancelling="session.chat.cancelling"
      :history-loading="session.historyLoading.value"
      :history-has-more="session.historyHasMore.value"
      :history-loading-older="session.historyLoadingOlder.value"
      :project-id="session.fileScope.value.projectId"
      :session-id="session.chat.chatId"
      :link-workspace-paths="linkWorkspacePaths"
      :composer-enabled="session.canPromptCurrent.value"
      :forking="session.forking.value"
      :fork-enabled="forkEnabled"
      :hide-process="hideProcess"
      :todos="session.todoItems.value"
      :todos-loading="session.todosLoading.value"
      :todos-error="session.todosError.value"
      :queue-enabled="true"
      :queued-messages="session.chat.queuedMessages"
      :queue-busy-ids="session.queuedBusyIds.value"
      :preview-replace-turn="session.previewReplaceTurn"
      @update:model-value="onInputUpdate"
      @fork-session="session.forkSession"
      @forward-review="forwardReviewToMain"
      @send="session.sendQuery"
      @replace-turn="session.replaceTurn"
      @load-older="session.loadOlderHistory"
      @hydrate-details="session.hydrateMessageDetails"
      @cancel="session.stopQuery"
      @feedback="session.sendFeedback"
      @permission="session.respondPermission"
      @permission-timeout="session.handlePermissionTimeout"
      @slash-command="session.handleSlashCommand"
      @open-file="(path) => emit('open-file', path)"
      @open-artifact="(path) => emit('open-artifact', path)"
      @workspace-file-uploaded="session.bumpFileTreeRefresh"
      @queue-send="session.sendQueuedMessageNow"
      @queue-edit="session.editQueuedMessage"
      @queue-delete="session.removeQueuedMessage"
    >
      <template v-if="session.isArchivedLegacy.value" #above-composer>
        <p class="archived-session-note" role="status">
          {{ t("chat.assistant.legacy.readonlyBanner") }}
        </p>
      </template>
      <template v-if="session.canPromptCurrent.value" #composer-left>
        <ComposerExtensionToolbar :disabled="session.historyLoading.value" />
      </template>
      <template v-if="session.canPromptCurrent.value" #composer-toolbar>
        <ModelPicker variant="composer" :on-apply="session.applyLlmChoice" />
      </template>
    </ChatPanel>
  </ReviewChatHost>
</template>

<script setup lang="ts">
import { computed, provide } from "vue";
import { t } from "@/i18n";
import ComposerExtensionToolbar from "@/components/ComposerExtensionToolbar.vue";
import ModelPicker from "@/components/ModelPicker.vue";
import ReviewChatHost from "@/components/ReviewChatHost.vue";
import ChatPanel from "@/panels/ChatPanel.vue";
import type { useAgentSession } from "@/composables/useAgentSession";
import { reviewSessionKey } from "@/composables/reviewContext";
import { useReviewSession } from "@/composables/useReviewSession";

export type AgentSessionHandle = ReturnType<typeof useAgentSession>;

const props = withDefaults(
  defineProps<{
    session: AgentSessionHandle;
    chatClass?: unknown;
    hideHead?: boolean;
    welcomeMessage?: string;
    linkWorkspacePaths?: boolean;
    forkEnabled?: boolean;
    hideProcess?: boolean;
    overlayOpen?: boolean;
  }>(),
  {
    hideHead: false,
    welcomeMessage: "",
    linkWorkspacePaths: true,
    forkEnabled: true,
    hideProcess: false,
    overlayOpen: false,
  },
);

const emit = defineEmits<{
  "open-file": [path: string];
  "open-artifact": [path: string];
}>();

const review = useReviewSession(
  computed(() => props.session.chat.chatId || null),
  computed(() => props.session.chat.messages),
);
provide(reviewSessionKey, review);

function onInputUpdate(value: string) {
  props.session.input.value = value;
}

function forwardReviewToMain(text: string) {
  props.session.sendQuery(undefined, undefined, text);
}
</script>

<style scoped>
.archived-session-note {
  margin: 0;
  padding: 10px 16px 14px;
  text-align: center;
  font-size: 12px;
  line-height: 1.5;
  color: var(--muted);
}
</style>
