<template>
  <section class="file-preview-stage">
    <FileTabStrip
      :items="stripItems"
      :active-id="activeStripId"
      :aria-label="t('chat.tabs.files')"
      @activate="onStripActivate"
      @close="onStripClose"
      @close-all="$emit('close-all')"
    >
      <template v-if="$slots.leading" #leading>
        <slot name="leading" />
      </template>
      <template v-if="stripActionTabs.length" #actions>
        <div
          v-for="tab in stripActionTabs"
          :key="tab.id"
          v-show="activeSpecialTab?.id === tab.id"
          :ref="(el) => setActionTarget(tab.id, el as HTMLElement | null)"
          class="special-tab-actions-slot"
        />
      </template>
    </FileTabStrip>
    <FilePreviewChrome v-if="activeTab && !activeSpecialTab" :path="activeTab.path">
      <slot name="tools" :tab="activeTab" />
    </FilePreviewChrome>
    <div class="stage-body">
      <PreviewPane
        v-if="!tabs.length"
        v-show="!activeSpecialTab"
        hide-head
        :active="!activeSpecialTab"
        :preview-path="null"
        preview-content=""
        :loading="false"
        error=""
        :project-id="projectId"
        :session-id="sessionId"
      />
      <PreviewPane
        v-for="tab in tabs"
        v-show="tab.path === shownPath && !activeSpecialTab"
        :key="`${tab.path}:${tab.revision || 0}`"
        hide-head
        :active="tab.path === shownPath && !activeSpecialTab"
        :preview-path="tab.path"
        :preview-content="tab.content"
        :truncation="tab.truncation"
        :loading="tab.loading"
        :error="tab.error"
        :project-id="projectId"
        :session-id="sessionId"
        :source="source"
        :in-session="enableWorkbenchTabs && !source"
        @open-artifact="(path) => $emit('open-artifact', path)"
      />
      <div
        v-for="tab in openSpecialTabs"
        :key="tab.id"
        v-show="activeSpecialTab?.id === tab.id"
        :class="['special-tab-host', tab.hostClass]"
      >
        <component
          :is="tab.component"
          :project-id="projectId"
          :session-id="sessionId"
          :readonly="readonly"
          :toolbar-target="tab.hasStripActions ? (actionTargets[tab.id] ?? null) : null"
        />
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, reactive } from "vue";
import FilePreviewChrome from "@/components/preview/FilePreviewChrome.vue";
import FileTabStrip from "@/components/preview/FileTabStrip.vue";
import {
  activateFirstOpenWorkbenchTab,
  deactivateAllWorkbenchTabs,
  getActiveWorkbenchTab,
  getWorkbenchTabs,
} from "@/extensions/registry";
import { t } from "@/i18n";
import {
  fileBasename,
  type PreviewFileSource,
  type WorkspacePreviewTab,
} from "@/lib/previewTabs";
import PreviewPane from "@/panels/PreviewPane.vue";

const props = withDefaults(
  defineProps<{
    tabs: WorkspacePreviewTab[];
    activePath: string | null;
    projectId?: string | null;
    sessionId?: string | null;
    source?: PreviewFileSource | null;
    /** Enable registered workbench special tabs (e.g. canvas, domain editors). False on FilesView/SnapshotView. */
    enableWorkbenchTabs?: boolean;
    readonly?: boolean;
  }>(),
  {
    projectId: null,
    sessionId: null,
    source: null,
    enableWorkbenchTabs: false,
    readonly: false,
  },
);

const emit = defineEmits<{
  activate: [path: string];
  close: [path: string];
  "close-all": [];
  "open-artifact": [path: string];
}>();

const actionTargets = reactive<Record<string, HTMLElement | null>>({});

function setActionTarget(id: string, el: HTMLElement | null) {
  actionTargets[id] = el;
}

const enabledSpecialTabs = computed(() => (props.enableWorkbenchTabs ? getWorkbenchTabs() : []));
const openSpecialTabs = computed(() => enabledSpecialTabs.value.filter((tab) => tab.isOpen()));
const stripActionTabs = computed(() => openSpecialTabs.value.filter((tab) => tab.hasStripActions));
const activeSpecialTab = computed(
  () => openSpecialTabs.value.find((tab) => tab.isActive()) ?? null,
);

const stripItems = computed(() => {
  const files = props.tabs.map((tab) => ({
    id: tab.path,
    title: fileBasename(tab.path),
    path: tab.path,
    closable: true,
    loading: tab.loading,
  }));
  const leading = openSpecialTabs.value.map((tab) => ({
    id: tab.id,
    title: tab.title(),
    closable: true,
  }));
  return [...leading, ...files];
});

function onStripActivate(id: string) {
  const special = openSpecialTabs.value.find((tab) => tab.id === id);
  if (special) {
    deactivateAllWorkbenchTabs(special.id);
    special.activate();
    return;
  }
  deactivateAllWorkbenchTabs();
  emit("activate", id);
}

function onStripClose(id: string) {
  const special = openSpecialTabs.value.find((tab) => tab.id === id);
  if (special) {
    special.close();
    if (!props.tabs.length && !getActiveWorkbenchTab()) {
      activateFirstOpenWorkbenchTab();
    }
    return;
  }
  emit("close", id);
}

const activeTab = computed(
  () => props.tabs.find((tab) => tab.path === props.activePath) || props.tabs[0] || null,
);
const shownPath = computed(() => activeTab.value?.path ?? null);
const activeStripId = computed(
  () => activeSpecialTab.value?.id || activeTab.value?.path || "",
);
</script>

<style scoped>
.file-preview-stage {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.file-preview-stage :deep(.file-tab-bar) {
  flex: none;
}

.special-tab-actions-slot {
  display: flex;
  align-items: center;
  padding: 2px 8px 2px 4px;
}

.stage-body {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
}

.stage-body :deep(.preview-pane),
.special-tab-host {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
}

.canvas-host {
  position: absolute;
  inset: 0;
  display: flex;
  min-width: 0;
  min-height: 0;
}
</style>
