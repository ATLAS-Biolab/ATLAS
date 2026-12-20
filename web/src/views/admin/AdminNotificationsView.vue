<template>
  <div class="admin-ntf">
    <div class="pagehead">
      <div class="pagehead-row">
        <h1>{{ t("admin.routes.notifications") }}</h1>
        <div class="pagehead-actions">
          <button type="button" class="btn" @click="toggleBatchMode">
            {{ t(batchMode ? "admin.notifications.cancelBatch" : "admin.notifications.batchEdit") }}
          </button>
          <button type="button" class="btn primary" @click="openCreate">
            <AtlasIcon name="i-plus" size="sm" />
            {{ t("admin.notifications.publish") }}
          </button>
        </div>
      </div>
      <AtlasPillSwitch
        class="status-switch"
        :count="statusTabs.length"
        :index="statusTabs.findIndex((tab) => tab.id === statusFilter)"
      >
        <button
          v-for="tab in statusTabs"
          :key="tab.id"
          type="button"
          :class="{ active: statusFilter === tab.id }"
          @click="setFilter(tab.id)"
        >
          {{ tab.label }}
        </button>
      </AtlasPillSwitch>
    </div>

    <p v-if="error" class="err">{{ error }}</p>

    <AtlasTable
      fill
      :class="{ 'is-batch': batchMode }"
      :loading="loading"
      :empty="!items.length"
      :empty-text="t('admin.notifications.empty')"
    >
      <template #top>
        <div v-if="batchMode && selectedIds.length" class="batch-bar">
          <span class="batch-count">
            {{ t("admin.notifications.selectedCount", { n: selectedIds.length }) }}
          </span>
          <button
            v-if="statusFilter !== 'archived' && hasPublishedSelected"
            type="button"
            class="btn"
            :disabled="busy"
            @click="openBatchConfirm('archive')"
          >
            {{ t("admin.notifications.batchArchive") }}
          </button>
          <button
            type="button"
            class="btn danger"
            :disabled="busy"
            @click="openBatchConfirm('delete')"
          >
            {{ t("admin.notifications.batchDelete") }}
          </button>
        </div>
      </template>
      <template #head>
        <tr>
          <th v-if="batchMode" class="col-check">
            <input
              type="checkbox"
              class="atlas-check"
              :checked="allPageChecked"
              :aria-label="t('admin.notifications.selectAll')"
              @change="toggleSelectAll"
            />
          </th>
          <th>{{ t("admin.notifications.colStatus") }}</th>
          <th>{{ t("admin.notifications.colCategory") }}</th>
          <th>{{ t("admin.notifications.colTitle") }}</th>
          <th>{{ t("admin.notifications.colTime") }}</th>
          <th>{{ t("admin.notifications.colPublisher") }}</th>
          <th>{{ t("admin.notifications.colReads") }}</th>
          <th>{{ t("admin.notifications.colEmails") }}</th>
          <th class="col-actions">{{ t("agents.colActions") }}</th>
        </tr>
      </template>
      <tr v-for="item in items" :key="item.id">
        <td v-if="batchMode" class="col-check">
          <input
            type="checkbox"
            class="atlas-check"
            :checked="selectedIds.includes(item.id)"
            :aria-label="item.title"
            @change="toggleSelect(item.id)"
          />
        </td>
        <td>
          <span class="status-cell">
            <span class="status-dot" :data-state="statusKey(item)" aria-hidden="true" />
            {{ statusLabel(item) }}
          </span>
        </td>
        <td>
          <span class="cat-tag">{{ tEnum("admin.notifications.category", item.category) }}</span>
        </td>
        <td class="cell-title" :title="item.title">{{ item.title }}</td>
        <td class="cell-date">
          <div>{{ formatShortDateTime(item.created_at) }}</div>
          <div class="cell-sub">
            {{ item.expire_at ? formatShortDateTime(item.expire_at) : t("admin.notifications.timeLongTerm") }}
          </div>
        </td>
        <td class="cell-muted" :title="item.created_by_name || item.created_by || undefined">
          {{ item.created_by_name || item.created_by || "—" }}
        </td>
        <td class="cell-muted cell-num">
          {{ item.read_count }} / {{ item.audience_snapshot_count }}
        </td>
        <td class="cell-num">
          <button
            v-if="item.email_stats.total > 0"
            type="button"
            class="email-link"
            @click="openEmails(item)"
          >
            <span>
              {{ t("admin.notifications.emailSummary", { sent: item.email_stats.sent, total: item.email_stats.total }) }}
            </span>
            <span v-if="item.email_stats.failed > 0" class="email-bad">
              {{ t("admin.notifications.emailFailedTag", { n: item.email_stats.failed }) }}
            </span>
            <span v-else-if="item.email_stats.pending + item.email_stats.sending > 0" class="email-warn">
              {{ t("admin.notifications.emailPendingTag", { n: item.email_stats.pending + item.email_stats.sending }) }}
            </span>
            <span v-else-if="item.email_stats.skipped > 0 && item.email_stats.sent === 0" class="email-muted">
              {{ t("admin.notifications.emailSkippedTag", { n: item.email_stats.skipped }) }}
            </span>
          </button>
          <span v-else class="muted">{{ t("admin.notifications.emailNone") }}</span>
        </td>
        <td class="col-actions">
          <div class="actions">
            <button
              v-if="item.status === 'published'"
              type="button"
              class="act-btn"
              :disabled="busy || batchMode"
              :title="batchMode ? t('admin.notifications.editDisabledInBatch') : undefined"
              @click="openEdit(item)"
            >
              {{ t("common.edit") }}
            </button>
            <button
              v-if="item.status === 'published'"
              type="button"
              class="act-btn"
              :disabled="busy"
              @click="openConfirm('archive', item)"
            >
              {{ t("admin.notifications.archive") }}
            </button>
            <button
              type="button"
              class="act-btn danger"
              :disabled="busy"
              @click="openConfirm('delete', item)"
            >
              {{ t("common.delete") }}
            </button>
          </div>
        </td>
      </tr>
    </AtlasTable>

    <AtlasPagination
      v-if="!loading"
      v-model:page="page"
      v-model:page-size="pageSize"
      :total="total"
    />

    <AdminNotificationEditorDialog
      :open="editorOpen"
      :editing="editingItem"
      :upload-image="uploadImage"
      :saving="saving"
      :error-msg="editorError"
      @close="editorOpen = false"
      @error="(msg) => (editorError = msg)"
      @submit="submitEditor"
    />

    <AdminNotificationEmailsDialog
      :open="emailsTarget !== null"
      :announcement="emailsTarget"
      :load-emails="loadEmails"
      :retry-failed-emails="retryFailedEmails"
      @close="emailsTarget = null"
      @retried="onEmailsRetried"
    />

    <AtlasAlertDialog
      :open="confirmIds.length > 0"
      :title="confirmKind === 'archive' ? t('admin.notifications.archiveTitle') : t('admin.notifications.deleteTitle')"
      :status="confirmKind === 'archive' ? 'warning' : 'danger'"
      :confirm-variant="confirmKind === 'archive' ? 'primary' : 'danger'"
      :confirm-label="confirmKind === 'archive' ? t('admin.notifications.archive') : t('common.delete')"
      :cancel-label="t('common.cancel')"
      :busy="busy"
      :dismissible="!busy"
      @cancel="confirmIds = []"
      @confirm="runConfirm"
    >
      <p>{{ confirmHint }}</p>
    </AtlasAlertDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import AdminNotificationEditorDialog from "@/components/admin/AdminNotificationEditorDialog.vue";
import AdminNotificationEmailsDialog from "@/components/admin/AdminNotificationEmailsDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import {
  useAdminNotifications,
  type AdminNotification,
  type AdminNotificationInput,
} from "@/composables/useAdminNotifications";
import { useToast } from "@/composables/useToast";
import { t, tEnum } from "@/i18n";
import { formatShortDateTime } from "@/lib/formatTime";

type StatusFilter = "" | "published" | "archived";
type ConfirmKind = "archive" | "delete";

const {
  items,
  total,
  loading,
  error,
  load,
  create,
  update,
  archive,
  remove,
  archiveMany,
  removeMany,
  uploadImage,
  loadEmails,
  retryFailedEmails,
} = useAdminNotifications();

const toast = useToast();
const statusFilter = ref<StatusFilter>("");
const page = ref(1);
const pageSize = ref(20);

const batchMode = ref(false);
const selectedIds = ref<string[]>([]);
const allPageChecked = computed(
  () => items.value.length > 0 && items.value.every((item) => selectedIds.value.includes(item.id)),
);
const hasPublishedSelected = computed(() =>
  items.value.some((item) => selectedIds.value.includes(item.id) && item.status === "published"),
);

const statusTabs = computed(() => [
  { id: "" as StatusFilter, label: t("common.all") },
  { id: "published" as StatusFilter, label: t("admin.notifications.statusPublished") },
  { id: "archived" as StatusFilter, label: t("admin.notifications.statusArchived") },
]);

const editorOpen = ref(false);
const editingItem = ref<AdminNotification | null>(null);
const saving = ref(false);
const editorError = ref("");

const emailsTarget = ref<AdminNotification | null>(null);
const confirmKind = ref<ConfirmKind>("archive");
const confirmTitle = ref("");
const confirmIds = ref<string[]>([]);
const busy = ref(false);

function statusKey(item: AdminNotification): "published" | "archived" {
  return item.status === "archived" ? "archived" : "published";
}

function statusLabel(item: AdminNotification): string {
  return statusKey(item) === "archived"
    ? t("admin.notifications.statusArchived")
    : t("admin.notifications.statusPublished");
}

async function refresh() {
  selectedIds.value = [];
  const requestedPage = page.value;
  await load({ status: statusFilter.value, page: requestedPage, pageSize: pageSize.value });
  if (
    !error.value &&
    page.value === requestedPage &&
    items.value.length === 0 &&
    total.value > 0 &&
    page.value > 1
  ) {
    page.value = Math.max(1, Math.ceil(total.value / pageSize.value));
  }
}

function setFilter(next: StatusFilter) {
  if (statusFilter.value === next) return;
  statusFilter.value = next;
  page.value = 1;
}

watch([page, pageSize, statusFilter], refresh);

function toggleBatchMode() {
  batchMode.value = !batchMode.value;
  if (!batchMode.value) selectedIds.value = [];
}

function toggleSelect(id: string) {
  selectedIds.value = selectedIds.value.includes(id)
    ? selectedIds.value.filter((x) => x !== id)
    : [...selectedIds.value, id];
}

function toggleSelectAll() {
  selectedIds.value = allPageChecked.value ? [] : items.value.map((item) => item.id);
}

function openCreate() {
  editingItem.value = null;
  editorError.value = "";
  editorOpen.value = true;
}

function openEdit(item: AdminNotification) {
  editingItem.value = item;
  editorError.value = "";
  editorOpen.value = true;
}

function openEmails(item: AdminNotification) {
  emailsTarget.value = item;
}

function onEmailsRetried(count: number) {
  toast.success(t("admin.notifications.emailRetryDone", { n: count }));
  refresh();
}

async function submitEditor(payload: AdminNotificationInput) {
  saving.value = true;
  editorError.value = "";
  try {
    if (editingItem.value) {
      await update(editingItem.value.id, payload);
      toast.success(t("admin.notifications.flashUpdated"));
    } else {
      await create(payload);
      toast.success(t("admin.notifications.flashPublished"));
    }
    editorOpen.value = false;
    refresh();
  } catch (exc) {
    editorError.value = exc instanceof Error ? exc.message : t("common.error.save");
  } finally {
    saving.value = false;
  }
}

function openConfirm(kind: ConfirmKind, item: AdminNotification) {
  confirmKind.value = kind;
  confirmTitle.value = item.title;
  confirmIds.value = [item.id];
}

function openBatchConfirm(kind: ConfirmKind) {
  if (!selectedIds.value.length) return;
  confirmKind.value = kind;
  confirmTitle.value =
    selectedIds.value.length === 1
      ? (items.value.find((item) => item.id === selectedIds.value[0])?.title ?? "")
      : "";
  confirmIds.value = [...selectedIds.value];
}

const confirmHint = computed(() => {
  if (confirmIds.value.length > 1 || !confirmTitle.value) {
    return confirmKind.value === "archive"
      ? t("admin.notifications.batchArchiveHint", { n: confirmIds.value.length })
      : t("admin.notifications.batchDeleteHint", { n: confirmIds.value.length });
  }
  return confirmKind.value === "archive"
    ? t("admin.notifications.archiveHint", { title: confirmTitle.value })
    : t("admin.notifications.deleteHint", { title: confirmTitle.value });
});

async function runConfirm() {
  const ids = confirmIds.value;
  if (!ids.length || busy.value) return;
  busy.value = true;
  try {
    if (ids.length === 1) {
      if (confirmKind.value === "archive") {
        await archive(ids[0]);
        toast.success(t("admin.notifications.flashArchived"));
      } else {
        await remove(ids[0]);
        toast.success(t("admin.notifications.flashDeleted"));
      }
    } else if (confirmKind.value === "archive") {
      toast.success(t("admin.notifications.flashBatchArchived", { n: await archiveMany(ids) }));
    } else {
      toast.success(t("admin.notifications.flashBatchDeleted", { n: await removeMany(ids) }));
    }
    confirmIds.value = [];
    selectedIds.value = [];
    refresh();
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.generic"));
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  refresh();
});
</script>

<style scoped>
.admin-ntf {
  flex: 1;
  min-height: 0;
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
  overflow: hidden;
}

.pagehead {
  flex: none;
}

.pagehead-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
}

.pagehead h1 {
  margin: 0;
  font-size: var(--fs-24, 1.5rem);
  font-weight: 680;
  letter-spacing: var(--track-tighter, -0.03em);
}

.pagehead-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.status-switch {
  margin-top: 12px;
}

.err {
  color: var(--err);
  margin: 0;
}

.muted {
  color: var(--muted);
}

.admin-ntf :deep(table.atlas-table > thead > tr > th),
.admin-ntf :deep(table.atlas-table > tbody > tr > td) {
  padding-inline: 10px;
}

.admin-ntf :deep(table.atlas-table > thead > tr > th:first-child),
.admin-ntf :deep(table.atlas-table > tbody > tr > td:first-child) {
  padding-inline-start: 14px;
}

.admin-ntf :deep(table.atlas-table > thead > tr > th:last-child),
.admin-ntf :deep(table.atlas-table > tbody > tr > td:last-child) {
  padding-inline-end: 14px;
}

.col-check {
  width: 2.25rem;
  text-align: center;
}

.batch-bar {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin-top: 4px;
  padding: 0.5rem 0.75rem;
  border-radius: 14px;
  background: var(--overlay-bg, var(--surface-2));
}

.batch-count {
  margin-right: auto;
  font-size: 0.85rem;
  color: var(--ink-2);
  font-variant-numeric: tabular-nums;
}

.col-actions {
  width: 1%;
  white-space: nowrap;
}

.status-cell {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  white-space: nowrap;
  font-size: 0.8rem;
  color: var(--ink-2);
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.status-dot[data-state="published"] {
  background: var(--ok, #16a34a);
}

.status-dot[data-state="archived"] {
  background: var(--muted);
}

.cat-tag {
  display: inline-flex;
  align-items: center;
  font-size: 0.72rem;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  white-space: nowrap;
  border: 1px solid var(--line);
  color: var(--ink-2);
  background: var(--surface-2);
}

.cell-title {
  max-width: 18rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
  color: var(--ink);
}

.is-batch :deep(table.atlas-table > thead > tr > th),
.is-batch :deep(table.atlas-table > tbody > tr > td) {
  padding-inline: 8px;
}

.is-batch .cell-title {
  max-width: 15rem;
}

.is-batch .actions {
  gap: 4px;
}

.cell-date {
  font-size: 0.8rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.cell-sub {
  font-size: 0.72rem;
  color: var(--muted-2, var(--muted));
}

.cell-muted {
  color: var(--ink-2);
  max-width: 7.5rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.email-link {
  display: inline-flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 2px 6px;
  margin: -2px -6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 0.8rem;
  cursor: pointer;
}

.email-link:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.email-bad {
  font-size: 0.72rem;
  color: var(--err);
  font-weight: 600;
}

.email-warn {
  font-size: 0.72rem;
  color: var(--warn);
}

.email-muted {
  font-size: 0.72rem;
  color: var(--muted);
}

.actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}
</style>
