<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import { t } from "@/i18n";
import { sessionListActionsKey } from "@/lib/sessionListActions";
import type { ChatSessionItem } from "@/types/session";

const TITLE_MAX = 120;

const props = defineProps<{
  session: ChatSessionItem;
  label: string;
  triggerClass: string;
}>();

const emit = defineEmits<{
  share: [];
  delete: [];
}>();

const actions = inject(sessionListActionsKey, null);
const open = ref(false);
const pos = ref({ top: 0, left: 0 });
const renameOpen = ref(false);
const renameValue = ref("");
const renameInput = ref<HTMLInputElement | null>(null);
const renameSaving = ref(false);

const items = computed<AtlasMenuItem[]>(() => [
  { id: "rename", icon: "i-pencil", label: t("chat.shell.renameSession") },
  { id: "unread", icon: "i-eye", label: t("chat.shell.markUnread") },
  { id: "share", icon: "i-share", label: t("snapshots.share") },
  {
    id: "delete",
    icon: "i-trash",
    label: t("chat.shell.deleteSession"),
    danger: true,
    separator: true,
  },
]);

const menuStyle = computed(() => ({
  top: `${pos.value.top}px`,
  left: `${pos.value.left}px`,
}));

const renameReady = computed(() => {
  const title = renameValue.value.trim();
  return title.length > 0 && title.length <= TITLE_MAX && !renameSaving.value;
});

function toggle(event: Event) {
  if (open.value) {
    close();
    return;
  }
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  const menuHeight = items.value.length * 36 + 28;
  const top = rect.bottom + menuHeight > window.innerHeight
    ? Math.max(8, rect.top - menuHeight - 4)
    : rect.bottom + 4;
  pos.value = { top, left: rect.right };
  open.value = true;
}

function close() {
  open.value = false;
}

function onDocPointer(event: PointerEvent) {
  if (!open.value) return;
  const target = event.target;
  if (!(target instanceof Element)) {
    close();
    return;
  }
  if (target.closest(`[data-session-menu="${props.session.id}"]`)) return;
  if (target.closest(".session-row-menu")) return;
  close();
}

function onKey(event: KeyboardEvent) {
  if (event.key !== "Escape") return;
  if (open.value) close();
  else if (renameOpen.value) renameOpen.value = false;
}

watch(renameOpen, async (value) => {
  if (!value) return;
  await nextTick();
  await nextTick();
  renameInput.value?.focus();
  renameInput.value?.select();
});

function onSelect(id: string) {
  close();
  if (id === "rename") {
    renameValue.value = props.label;
    renameOpen.value = true;
    return;
  }
  if (id === "unread") {
    void actions?.markSessionUnread(props.session.id);
    return;
  }
  if (id === "share") emit("share");
  if (id === "delete") emit("delete");
}

async function saveRename() {
  const title = renameValue.value.trim();
  if (!renameReady.value || !actions) return;
  if (title === props.label) {
    renameOpen.value = false;
    return;
  }
  renameSaving.value = true;
  try {
    const ok = await actions.renameSession(props.session.id, title);
    if (ok) renameOpen.value = false;
  } finally {
    renameSaving.value = false;
  }
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointer, true);
  document.addEventListener("keydown", onKey);
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocPointer, true);
  document.removeEventListener("keydown", onKey);
});
</script>

<template>
  <span
    :class="[triggerClass, 'session-row-more', { 'is-open': open }]"
    :data-session-menu="session.id"
    role="button"
    tabindex="0"
    aria-haspopup="menu"
    :aria-expanded="open"
    :aria-label="t('chat.shell.sessionActions')"
    :title="t('chat.shell.sessionActions')"
    @click.stop="toggle"
    @keydown.enter.stop.prevent="toggle"
    @keydown.space.stop.prevent="toggle"
  >
    <AtlasIcon name="i-dots" size="sm" />
  </span>
  <Teleport to="body">
    <AtlasMenu
      v-if="open"
      class="session-row-menu"
      :style="menuStyle"
      :items="items"
      @select="onSelect"
    />
    <div v-if="renameOpen" class="session-rename-host" @pointerdown.stop>
      <BaseDialog
        :open="true"
        :title="t('chat.shell.renameSession')"
        size="sm"
        :z-index="1300"
        @close="renameOpen = false"
      >
        <label class="atlas-search">
          <input
            ref="renameInput"
            v-model="renameValue"
            type="text"
            :maxlength="TITLE_MAX"
            :aria-label="t('chat.shell.renameSession')"
            @keydown.enter.prevent="saveRename"
          />
        </label>
        <template #footer>
          <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="renameOpen = false">
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-alert-btn atlas-alert-btn--primary"
            :disabled="!renameReady || renameSaving"
            @click="saveRename"
          >
            {{ t("common.confirm") }}
          </button>
        </template>
      </BaseDialog>
    </div>
  </Teleport>
</template>

<style scoped>
.session-row-menu {
  position: fixed;
  z-index: 1200;
  transform: translateX(-100%);
}
</style>
