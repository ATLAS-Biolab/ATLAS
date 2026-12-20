<template>
  <ChatUiFeedbackForm
    v-if="block.kind === 'feedback.form'"
    :block="block"
    :variant="variant"
    @feedback="(v: string) => emit('feedback', v)"
  />
  <div
    v-else-if="extensionBlock"
    class="ui-surface"
    :class="[
      extensionBlock.frameless ? 'ui-surface--frameless' : 'ui-surface--framed',
      extensionBlock.blockClass,
    ]"
  >
    <strong v-if="showExtensionTitle" class="ui-surface-title">{{ displayTitle }}</strong>
    <component
      :is="extensionBlock.component"
      :block="block"
      :variant="variant"
      :readonly="readonly"
      @feedback="(v: string) => emit('feedback', v)"
      @open-file="(p: string) => emit('open-file', p)"
      @open-artifact="(p: string) => emit('open-artifact', p)"
    />
  </div>
  <div v-else-if="block.kind === 'info'" class="ui-surface ui-surface--framed">
    <div class="info-callout" :class="`level-${infoLevel}`">
      <strong v-if="infoTitle">{{ infoTitle }}</strong>
      <p>{{ infoBody }}</p>
    </div>
  </div>
  <LegacyChatUiBlock
    v-else
    :block="block"
    :variant="variant"
    :readonly="readonly"
    :project-id="projectId"
    :session-id="sessionId"
    @feedback="(v: string) => emit('feedback', v)"
    @open-file="(p: string) => emit('open-file', p)"
    @open-artifact="(p: string) => emit('open-artifact', p)"
  />
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent } from "vue";
import ChatUiFeedbackForm from "@/components/chatUi/ChatUiFeedbackForm.vue";
import { getChatUiBlockContribution } from "@/extensions/registry";
import { shouldShowUiBlockTitle, uiBlockDisplayTitle } from "@/lib/chatUiKind";
import type { UiBlock } from "@/types/message";

const LegacyChatUiBlock = defineAsyncComponent(() => import("@/components/ChatUiBlock.vue"));

const props = withDefaults(
  defineProps<{
    block: UiBlock;
    variant?: "inline" | "dock";
    readonly?: boolean;
    projectId?: string | null;
    sessionId?: string | null;
  }>(),
  { variant: "inline", readonly: false, projectId: null, sessionId: null },
);

const emit = defineEmits<{
  feedback: [value: string];
  "open-file": [path: string];
  "open-artifact": [path: string];
}>();

const extensionBlock = computed(() => getChatUiBlockContribution(props.block.kind));
const showExtensionTitle = computed(
  () => Boolean(extensionBlock.value && !extensionBlock.value.hideTitle && shouldShowUiBlockTitle(props.block)),
);
const displayTitle = computed(() => uiBlockDisplayTitle(props.block));

const infoLevel = computed(() => {
  const lvl = props.block.payload.level;
  return typeof lvl === "string" ? lvl : "info";
});
const infoTitle = computed(() => {
  const title = props.block.payload.title;
  if (typeof title === "string" && title.trim()) return title;
  return shouldShowUiBlockTitle(props.block) ? uiBlockDisplayTitle(props.block) : "";
});
const infoBody = computed(() => String(props.block.payload.body || ""));
</script>

<style scoped>
.ui-surface {
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ui-surface--framed {
  margin-top: 0.5rem;
  padding: 0.75rem;
  border: 1px solid var(--line-2);
  border-radius: 8px;
  background: var(--bg);
}
.ui-surface--frameless {
  margin-top: 0.35rem;
  padding: 0;
  border: none;
  background: transparent;
  border-radius: 0;
}
.ui-surface-title {
  display: block;
  margin: 0 0 0.5rem;
  font-size: 0.86rem;
  min-width: 0;
}
.info-callout {
  border-left: 3px solid var(--blue);
  background: var(--blue-soft);
  padding: 0.5rem 0.7rem;
  border-radius: 4px;
  font-size: 0.85rem;
}
.info-callout.level-success {
  border-left-color: var(--ok);
  background: var(--ok-soft);
}
.info-callout.level-warning {
  border-left-color: var(--warn);
  background: var(--warn-soft);
}
.info-callout.level-error {
  border-left-color: var(--err);
  background: var(--err-soft);
}
.info-callout p {
  margin: 0.2rem 0 0;
}
</style>
