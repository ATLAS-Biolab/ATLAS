<script setup lang="ts">
import { nextTick, ref, useId, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { fileBasename } from "@/composables/filePathChip";
import { t } from "@/i18n";
import type { QueuedMessageItem } from "@/types/stream";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    items: QueuedMessageItem[];
    querying?: boolean;
    cancelling?: boolean;
    busyIds?: string[];
  }>(),
  {
    querying: false,
    cancelling: false,
    busyIds: () => [],
  },
);

const emit = defineEmits<{
  send: [itemId: string];
  edit: [itemId: string, content: string];
  delete: [itemId: string];
}>();

const expanded = ref(true);
const editingId = ref<string | null>(null);
const editDraft = ref("");
const editInputRef = ref<HTMLTextAreaElement | HTMLTextAreaElement[] | null>(null);
const baseId = useId();
const triggerId = `${baseId}-trigger`;
const contentId = `${baseId}-content`;

watch(
  () => props.items.length,
  (next, prev) => {
    if (next > 0 && prev === 0) expanded.value = true;
    if (next === 0) editingId.value = null;
  },
);

watch(
  () => props.items.map((item) => item.id).join(","),
  () => {
    if (editingId.value && !props.items.some((item) => item.id === editingId.value)) {
      editingId.value = null;
      editDraft.value = "";
    }
  },
);

function isBusy(itemId: string): boolean {
  return props.busyIds.includes(itemId);
}

function toggle() {
  expanded.value = !expanded.value;
}

function startEdit(item: QueuedMessageItem) {
  editingId.value = item.id;
  editDraft.value = item.content;
  expanded.value = true;
  void nextTick(() => {
    const raw = editInputRef.value;
    const el = Array.isArray(raw) ? raw[0] : raw;
    el?.focus();
    el?.select();
  });
}

function cancelEdit() {
  editingId.value = null;
  editDraft.value = "";
}

function saveEdit(itemId: string) {
  const trimmed = editDraft.value.trim();
  if (!trimmed) return;
  const current = props.items.find((row) => row.id === itemId);
  editingId.value = null;
  editDraft.value = "";
  if (current && current.content.trim() === trimmed) return;
  emit("edit", itemId, trimmed);
}

function onEditKeydown(event: KeyboardEvent, itemId: string) {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    saveEdit(itemId);
  } else if (event.key === "Escape") {
    event.preventDefault();
    cancelEdit();
  }
}

function displayLabel(item: QueuedMessageItem): string {
  const text = item.content.trim();
  if (text) return text;
  const firstAtt = item.attachments?.[0];
  if (firstAtt) return firstAtt.name || fileBasename(firstAtt.path);
  const firstMention = item.composer_context?.mentions?.[0];
  if (firstMention) return `@${firstMention.label}`;
  return item.composer_context?.slash_command?.raw || "";
}
</script>

<template>
  <section
    v-if="items.length > 0"
    class="queued-drawer"
    :aria-label="t('chat.composer.queue.title')"
    data-testid="queued-messages-drawer"
    v-bind="$attrs"
  >
    <button
      :id="triggerId"
      type="button"
      class="queued-drawer__head"
      :aria-expanded="expanded"
      :aria-controls="contentId"
      :title="expanded ? t('chat.composer.queue.collapse') : t('chat.composer.queue.expand')"
      @click="toggle"
    >
      <span class="queued-drawer__title">{{ t("chat.composer.queue.title") }}</span>
      <span class="queued-drawer__badge">{{ items.length }}</span>
      <span class="queued-drawer__subtitle">
        {{
          querying
            ? t("chat.composer.queue.subtitleRunning")
            : t("chat.composer.queue.subtitlePaused")
        }}
      </span>
      <span class="queued-drawer__chev" :class="{ 'is-collapsed': !expanded }" aria-hidden="true">
        <AtlasIcon name="i-chevron" size="xs" />
      </span>
    </button>

    <div
      :id="contentId"
      class="queued-drawer__panel"
      :class="{ 'is-open': expanded }"
      role="region"
      :aria-labelledby="triggerId"
      :aria-hidden="expanded ? undefined : true"
      :inert="!expanded"
    >
      <div class="queued-drawer__clip">
        <ul class="queued-drawer__list">
          <li
            v-for="item in items"
            :key="item.id"
            class="queued-drawer__item"
            data-testid="queued-message-item"
          >
            <template v-if="editingId === item.id">
              <div class="queued-drawer__edit">
                <textarea
                  ref="editInputRef"
                  v-model="editDraft"
                  rows="1"
                  class="queued-drawer__input"
                  :aria-label="t('chat.composer.queue.edit')"
                  :disabled="isBusy(item.id)"
                  @keydown="onEditKeydown($event, item.id)"
                />
                <span v-if="item.attachments?.length" class="queued-drawer__meta">
                  <AtlasIcon name="i-paperclip" size="xs" />
                  <span>{{ item.attachments.length }}</span>
                </span>
                <div class="queued-drawer__actions">
                  <button
                    type="button"
                    class="queued-drawer__btn"
                    :title="t('chat.composer.queue.save')"
                    :aria-label="t('chat.composer.queue.save')"
                    :disabled="isBusy(item.id) || !editDraft.trim()"
                    @click="saveEdit(item.id)"
                  >
                    <AtlasIcon name="i-check" size="xs" />
                  </button>
                  <button
                    type="button"
                    class="queued-drawer__btn"
                    :title="t('chat.composer.queue.cancel')"
                    :aria-label="t('chat.composer.queue.cancel')"
                    :disabled="isBusy(item.id)"
                    @click="cancelEdit"
                  >
                    <AtlasIcon name="i-x" size="xs" />
                  </button>
                </div>
              </div>
            </template>
            <template v-else>
              <span class="queued-drawer__text" :title="displayLabel(item)">
                {{ displayLabel(item) }}
              </span>
              <span v-if="item.attachments?.length" class="queued-drawer__meta">
                <AtlasIcon name="i-paperclip" size="xs" />
                <span>{{ item.attachments.length }}</span>
              </span>
              <div class="queued-drawer__actions">
                <button
                  type="button"
                  class="queued-drawer__btn"
                  :title="
                    querying
                      ? t('chat.composer.queue.sendNowInterrupt')
                      : t('chat.composer.queue.sendNow')
                  "
                  :aria-label="
                    querying
                      ? t('chat.composer.queue.sendNowInterrupt')
                      : t('chat.composer.queue.sendNow')
                  "
                  :disabled="isBusy(item.id) || cancelling"
                  @click="emit('send', item.id)"
                >
                  <AtlasIcon name="i-arrow-r" size="xs" />
                </button>
                <button
                  type="button"
                  class="queued-drawer__btn"
                  :title="t('chat.composer.queue.edit')"
                  :aria-label="t('chat.composer.queue.edit')"
                  :disabled="isBusy(item.id)"
                  @click="startEdit(item)"
                >
                  <AtlasIcon name="i-pencil" size="xs" />
                </button>
                <button
                  type="button"
                  class="queued-drawer__btn queued-drawer__btn--danger"
                  :title="t('chat.composer.queue.delete')"
                  :aria-label="t('chat.composer.queue.delete')"
                  :disabled="isBusy(item.id)"
                  @click="emit('delete', item.id)"
                >
                  <AtlasIcon name="i-trash" size="xs" />
                </button>
              </div>
            </template>
          </li>
        </ul>
      </div>
    </div>
  </section>
</template>

<style scoped>
.queued-drawer {
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  border: 1px solid color-mix(in srgb, var(--ink) 12%, transparent);
  border-bottom: 0;
  border-radius: 12px 12px 0 0;
  background: var(--surface, color-mix(in srgb, var(--ink) 3%, var(--bg)));
  color: var(--ink);
}

.queued-drawer__head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 32px;
  margin: 0;
  padding: 6px 12px;
  border: 0;
  border-radius: inherit;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.queued-drawer__head:hover {
  background: color-mix(in srgb, var(--ink) 4%, transparent);
}

.queued-drawer__head:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 2px var(--blue);
}

.queued-drawer__title {
  flex: none;
  font-size: 13px;
  font-weight: 550;
  line-height: 18px;
  color: var(--ink);
}

.queued-drawer__badge {
  display: inline-grid;
  flex: none;
  place-items: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: var(--r-pill, 999px);
  background: color-mix(in srgb, var(--ink) 8%, transparent);
  color: var(--ink-2, var(--ink));
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1;
}

.queued-drawer__subtitle {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 12px;
  line-height: 18px;
  color: var(--muted);
  white-space: nowrap;
  text-overflow: ellipsis;
}

.queued-drawer__chev {
  display: grid;
  flex: none;
  place-items: center;
  width: 16px;
  height: 16px;
  color: var(--muted);
  transition: transform 0.2s var(--ease-out);
}

.queued-drawer__chev.is-collapsed {
  transform: rotate(180deg);
}

.queued-drawer__panel {
  display: grid;
  grid-template-rows: 0fr;
  overflow: hidden;
  transition: grid-template-rows 0.22s var(--ease-out);
}

.queued-drawer__panel.is-open {
  grid-template-rows: 1fr;
}

.queued-drawer__clip {
  min-height: 0;
  overflow: hidden;
}

.queued-drawer__list {
  margin: 0;
  padding: 0 8px 6px;
  list-style: none;
}

.queued-drawer__item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 32px;
  padding: 2px 4px;
  border-radius: 8px;
}

.queued-drawer__item:hover {
  background: color-mix(in srgb, var(--ink) 3%, transparent);
}

.queued-drawer__text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  line-height: 20px;
  color: var(--ink);
  white-space: nowrap;
  text-overflow: ellipsis;
}

.queued-drawer__meta {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
}

.queued-drawer__actions {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
}

.queued-drawer__btn {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    color 0.14s var(--ease),
    background-color 0.14s var(--ease);
}

.queued-drawer__btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink) 7%, transparent);
  color: var(--ink);
}

.queued-drawer__btn--danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--err) 12%, transparent);
  color: var(--err);
}

.queued-drawer__btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.queued-drawer__btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--blue);
}

.queued-drawer__edit {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.queued-drawer__input {
  flex: 1;
  min-width: 0;
  min-height: 26px;
  max-height: 96px;
  padding: 3px 8px;
  border: 1px solid var(--line-strong, color-mix(in srgb, var(--ink) 18%, transparent));
  border-radius: 6px;
  background: var(--bg);
  color: var(--ink);
  font: inherit;
  font-size: 13px;
  line-height: 18px;
  resize: none;
  field-sizing: content;
}

.queued-drawer__input:focus {
  outline: none;
  border-color: var(--blue);
}

@media (prefers-reduced-motion: reduce) {
  .queued-drawer__panel,
  .queued-drawer__chev,
  .queued-drawer__btn {
    transition: none;
  }
}
</style>
