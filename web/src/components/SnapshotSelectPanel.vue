<template>
  <ChatPanel
    readonly
    hide-head
    message-nav-variant="rail"
    model-value=""
    :messages="messages"
    :pending-permission="null"
    :history-loading="loading"
    :project-id="projectId"
    :session-id="sessionId"
    :selection="selection"
  >
    <template #footer>
      <footer class="snap-select-bar">
        <p v-if="error" class="snap-select-error">{{ error }}</p>
        <template v-else>
          <label class="snap-select-all">
            <input
              type="checkbox"
              class="atlas-check"
              :checked="allChecked"
              :indeterminate="checked.size > 0 && !allChecked"
              :disabled="!selectableIds.length"
              @change="toggleAll"
            />
            {{ t("common.selectAll") }}
          </label>
          <span class="snap-select-count">
            {{ t("snapshots.selectedTurns", { count: checked.size }) }}
          </span>
        </template>
        <div class="snap-select-actions">
          <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="linksOpen = true">
            {{ t("snapshots.links.manage") }}
          </button>
          <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="emit('close')">
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-alert-btn atlas-alert-btn--primary"
            :disabled="!checked.size"
            @click="dialogOpen = true"
          >
            {{ t("snapshots.createLink") }}
          </button>
        </div>
      </footer>
    </template>
  </ChatPanel>
  <SnapshotCreateDialog
    :open="dialogOpen"
    :session-id="sessionId"
    :project-id="projectId"
    :session-title="sessionTitle"
    :turn-ids="selectedIds"
    :suggested-files="referencedFiles"
    :allow-public-snapshots="allowPublicSnapshots"
    @created="created = true"
    @close="onDialogClose"
  />
  <SnapshotLinksDialog :open="linksOpen" @close="linksOpen = false" />
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import SnapshotCreateDialog from "@/components/SnapshotCreateDialog.vue";
import SnapshotLinksDialog from "@/components/SnapshotLinksDialog.vue";
import { snapshotDisplayMessages, useSnapshots } from "@/composables/useSnapshots";
import { t } from "@/i18n";
import ChatPanel, { type TurnSelection } from "@/panels/ChatPanel.vue";
import type { SnapshotTurn } from "@/types/snapshot";

const props = defineProps<{
  sessionId: string;
  projectId?: string | null;
  sessionTitle?: string;
}>();

const emit = defineEmits<{ close: [] }>();

const { previewSnapshotInfo } = useSnapshots();

const turns = ref<SnapshotTurn[]>([]);
const allowPublicSnapshots = ref(true);
const loading = ref(true);
const error = ref("");
const checked = ref(new Set<string>());
const dialogOpen = ref(false);
const created = ref(false);
const linksOpen = ref(false);

const messages = computed(() =>
  snapshotDisplayMessages(
    turns.value.flatMap((turn) => turn.messages),
    props.sessionId,
  ),
);

const turnByMessage = computed(() => {
  const map = new Map<string, string>();
  for (const turn of turns.value) {
    for (const message of turn.messages) map.set(message.id, turn.id);
  }
  return map;
});

const selectableIds = computed(() =>
  turns.value.filter((turn) => turn.selectable).map((turn) => turn.id),
);

const allChecked = computed(
  () => selectableIds.value.length > 0 && checked.value.size === selectableIds.value.length,
);

/** 按会话顺序提交。 */
const selectedIds = computed(() => selectableIds.value.filter((id) => checked.value.has(id)));

/** 勾选轮次里引用的 /workspace 文件，供分享弹窗一键勾选打包（不默认自动分享）。 */
const referencedFiles = computed(() => {
  const seen = new Set<string>();
  const out: Array<{ path: string; name: string }> = [];
  for (const turn of turns.value) {
    if (!turn.selectable || !checked.value.has(turn.id)) continue;
    for (const message of turn.messages) {
      for (const mention of message.data.composer_mentions ?? []) {
        if (mention.kind !== "workspace_path" || !mention.id || seen.has(mention.id)) continue;
        seen.add(mention.id);
        out.push({
          path: mention.id,
          name: mention.label || mention.id.split("/").pop() || mention.id,
        });
      }
    }
  }
  return out;
});

const selection: TurnSelection = {
  groupOf: (messageId) => turnByMessage.value.get(messageId) ?? null,
  enabled: (groupId) => selectableIds.value.includes(groupId),
  checked: (groupId) => checked.value.has(groupId),
  toggle: (groupId) => {
    const next = new Set(checked.value);
    if (!next.delete(groupId)) next.add(groupId);
    checked.value = next;
  },
};

function toggleAll() {
  checked.value = new Set(allChecked.value ? [] : selectableIds.value);
}

function onDialogClose() {
  dialogOpen.value = false;
  if (created.value) emit("close");
}

onMounted(async () => {
  try {
    const info = await previewSnapshotInfo(props.sessionId);
    turns.value = info.turns;
    allowPublicSnapshots.value = info.allowPublicSnapshots;
    checked.value = new Set(selectableIds.value);
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("snapshots.loadFailed");
  } finally {
    loading.value = false;
  }
});
</script>

<style scoped>
.snap-select-bar {
  display: flex;
  align-items: center;
  gap: 0.9rem;
  padding: 0.7rem 1rem;
  border-top: 1px solid var(--atlas-border);
  background: var(--bg);
  font-size: 0.85rem;
}

.snap-select-all {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  cursor: pointer;
}

.snap-select-count {
  color: var(--atlas-fg-muted);
}

.snap-select-error {
  margin: 0;
  color: var(--atlas-danger);
}

.snap-select-actions {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
