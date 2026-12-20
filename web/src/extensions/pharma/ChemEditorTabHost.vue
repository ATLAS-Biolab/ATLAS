<script setup lang="ts">
import { defineAsyncComponent } from "vue";
import {
  notifyWorkspaceFileSaved,
  notifyWorkspaceFocusChat,
} from "@/extensions/workspaceBus";

const KetcherEditor = defineAsyncComponent(() => import("@/components/chem/KetcherEditor.vue"));

withDefaults(
  defineProps<{
    projectId?: string | null;
    sessionId?: string | null;
    readonly?: boolean;
    toolbarTarget?: HTMLElement | null;
  }>(),
  {
    projectId: null,
    sessionId: null,
    readonly: false,
    toolbarTarget: null,
  },
);

function onSaved(payload: { path: string; overwritten: boolean }) {
  notifyWorkspaceFileSaved(payload);
}

function onSentToChat() {
  notifyWorkspaceFocusChat();
}
</script>

<template>
  <KetcherEditor
    :project-id="projectId"
    :session-id="sessionId"
    :readonly="readonly"
    :toolbar-target="toolbarTarget"
    @saved="onSaved"
    @sent-to-chat="onSentToChat"
  />
</template>
