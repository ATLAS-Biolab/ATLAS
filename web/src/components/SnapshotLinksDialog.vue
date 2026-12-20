<template>
  <BaseDialog
    class="links-dialog"
    :open="open"
    :title="t('snapshots.links.title')"
    :description="t('snapshots.links.description')"
    size="lg"
    :z-index="110"
    @close="emit('close')"
  >
    <p v-if="loading" class="links-note">{{ t("common.loading") }}</p>
    <p v-else-if="error" class="links-note links-error">{{ error }}</p>
    <p v-else-if="!items.length" class="links-note">{{ t("snapshots.links.empty") }}</p>
    <div v-else class="atlas-table-root atlas-table-root--fill links-table-root">
      <div class="atlas-table-scroll">
        <table class="links-table data-table">
      <thead>
        <tr>
          <th>{{ t("snapshots.links.name") }}</th>
          <th>{{ t("snapshots.links.sharedAt") }}</th>
          <th aria-hidden="true" />
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.id">
          <td class="links-name">
            <a :href="`/snapshots/${item.id}`" target="_blank" rel="noopener" :title="item.title">
              {{ item.title || t("snapshots.untitled") }}
            </a>
            <span v-if="item.audience === 'link' || item.audience === 'authenticated'" class="links-audience">
              {{
                item.audience === "authenticated"
                  ? t("snapshots.audienceAuthenticated")
                  : t("snapshots.audiencePublic")
              }}
            </span>
          </td>
          <td class="links-date">{{ formatDate(item.created_at) }}</td>
          <td class="links-action">
            <button
              v-if="item.link_path"
              type="button"
              class="links-icon"
              :title="copiedId === item.id ? t('common.copied') : t('snapshots.links.copy')"
              :aria-label="copiedId === item.id ? t('common.copied') : t('snapshots.links.copy')"
              @click="copyLink(item)"
            >
              <AtlasIcon :name="copiedId === item.id ? 'i-check' : 'i-copy'" size="sm" />
            </button>
            <button
              v-else-if="item.audience === 'link' || item.audience === 'authenticated'"
              type="button"
              class="links-icon"
              disabled
              :title="t('snapshots.links.linkUnavailable')"
              :aria-label="t('snapshots.links.linkUnavailable')"
            >
              <AtlasIcon name="i-copy" size="sm" />
            </button>
            <button
              type="button"
              class="links-icon links-delete"
              :title="t('snapshots.links.delete')"
              :aria-label="t('snapshots.links.delete')"
              :disabled="busy"
              @click="remove([item.id])"
            >
              <AtlasIcon name="i-trash" size="sm" />
            </button>
          </td>
        </tr>
      </tbody>
        </table>
      </div>
    </div>

    <template #footer>
      <button
        v-if="items.length"
        type="button"
        class="atlas-btn atlas-btn-danger"
        :disabled="busy"
        @click="removeAll"
      >
        {{ confirmAll ? t("snapshots.links.confirmDeleteAll") : t("snapshots.links.deleteAll") }}
      </button>
    </template>
  </BaseDialog>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { snapshotPageUrl, useSnapshots } from "@/composables/useSnapshots";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { formatDate } from "@/lib/formatTime";
import type { SnapshotSummary } from "@/types/snapshot";
import { copyTextToClipboard } from "@/utils/clipboard";

const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ close: [] }>();

const { listMySnapshots, deleteSnapshot } = useSnapshots();
const toast = useToast();

const items = ref<SnapshotSummary[]>([]);
const loading = ref(false);
const busy = ref(false);
const error = ref("");
/** 删除全部需要再点一次确认。 */
const confirmAll = ref(false);
const copiedId = ref("");
let copiedTimer: ReturnType<typeof setTimeout> | null = null;

function clearCopiedTimer() {
  if (!copiedTimer) return;
  clearTimeout(copiedTimer);
  copiedTimer = null;
}

async function copyLink(item: SnapshotSummary) {
  if (!item.link_path) return;
  const ok = await copyTextToClipboard(snapshotPageUrl(item.link_path));
  if (!ok) {
    copiedId.value = "";
    toast.warning(t("snapshots.copyFailed"));
    return;
  }
  copiedId.value = item.id;
  toast.success(t("snapshots.linkCopied"));
  clearCopiedTimer();
  copiedTimer = setTimeout(() => {
    copiedId.value = "";
    copiedTimer = null;
  }, 2000);
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    items.value = await listMySnapshots();
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("snapshots.links.loadFailed");
  } finally {
    loading.value = false;
  }
}

async function remove(ids: string[]) {
  busy.value = true;
  error.value = "";
  try {
    for (const id of ids) {
      await deleteSnapshot(id);
      items.value = items.value.filter((item) => item.id !== id);
    }
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("snapshots.links.deleteFailed");
  } finally {
    busy.value = false;
  }
}

async function removeAll() {
  if (!confirmAll.value) {
    confirmAll.value = true;
    return;
  }
  confirmAll.value = false;
  await remove(items.value.map((item) => item.id));
}

onBeforeUnmount(clearCopiedTimer);

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    confirmAll.value = false;
    copiedId.value = "";
    clearCopiedTimer();
    void load();
  },
  { immediate: true },
);
</script>

<style scoped>
.links-dialog :deep(.dialog) {
  width: min(100%, 48rem);
}

.links-table-root {
  max-height: min(56vh, 30rem);
}

.links-note {
  margin: 0;
  padding: 1.5rem 0;
  color: var(--atlas-fg-subtle);
  font-size: 0.85rem;
  text-align: center;
}

.links-error {
  color: var(--atlas-danger);
}

.links-table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  font-size: 0.85rem;
  table-layout: fixed;
}

.links-table th {
  padding: 0.6rem 0.9rem;
  color: var(--atlas-fg-subtle);
  font-weight: 500;
  text-align: left;
}

.links-table td {
  padding: 0.55rem 0.9rem;
  border-top: 1px solid var(--atlas-border);
}

.links-table th:nth-child(2) {
  width: 9rem;
}

.links-table th:last-child {
  width: 5.2rem;
}

.links-name a {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--atlas-fg);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.links-audience {
  display: block;
  margin-top: 0.15rem;
  font-size: 0.75rem;
  color: var(--atlas-fg-subtle);
}

.links-icon:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.links-date {
  color: var(--atlas-fg-muted);
}

.links-action {
  text-align: right;
  white-space: nowrap;
}

.links-icon {
  display: inline-grid;
  place-items: center;
  width: 1.8rem;
  height: 1.8rem;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--atlas-fg-subtle);
  cursor: pointer;
}

.links-icon:hover:not(:disabled) {
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
}

.links-delete:hover:not(:disabled) {
  color: var(--atlas-danger);
}
</style>
