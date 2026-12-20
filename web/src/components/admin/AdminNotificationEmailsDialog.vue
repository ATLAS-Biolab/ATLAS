<template>
  <BaseDialog
    class="ntf-emails-dialog"
    :open="open"
    :title="t('admin.notifications.emailModalTitle')"
    :description="announcement?.title"
    size="lg"
    @close="emit('close')"
  >
    <div class="emails-body">
      <div class="emails-bar">
        <div class="stats-chips">
          <button
            v-for="chip in chips"
            :key="chip.status"
            type="button"
            class="stat-chip"
            :class="{ active: statusFilter === chip.status }"
            @click="setStatus(chip.status)"
          >
            <span>{{ chip.label }}</span>
            <strong>{{ chip.count }}</strong>
          </button>
        </div>
        <button
          v-if="stats.failed > 0 && announcement?.status === 'published'"
          type="button"
          class="btn primary"
          :disabled="retrying"
          @click="onRetry"
        >
          {{ t("admin.notifications.emailRetryFailed", { n: stats.failed }) }}
        </button>
      </div>

      <p v-if="error" class="err">{{ error }}</p>

      <AtlasTable
        :loading="loading"
        :empty="!items.length"
        :empty-text="t('admin.notifications.emailEmpty')"
      >
        <template #head>
          <tr>
            <th>{{ t("admin.notifications.emailColAddress") }}</th>
            <th>{{ t("admin.notifications.emailColStatus") }}</th>
            <th class="num">{{ t("admin.notifications.emailColRetries") }}</th>
            <th>{{ t("admin.notifications.emailColError") }}</th>
            <th class="num">{{ t("admin.notifications.emailColSentAt") }}</th>
          </tr>
        </template>
        <tr v-for="row in items" :key="row.id">
          <td>{{ row.address }}</td>
          <td>
            <span class="st-tag" :data-status="row.status">
              {{ tEnum("admin.notifications.emailStatus", row.status) }}
            </span>
          </td>
          <td class="num">{{ row.retry_count }}</td>
          <td class="cell-err" :title="row.error || undefined">{{ row.error || "—" }}</td>
          <td class="num muted">
            {{ row.sent_at ? formatShortDateTime(row.sent_at) : "—" }}
          </td>
        </tr>
      </AtlasTable>

      <AtlasPagination
        v-if="!loading && total > pageSize"
        v-model:page="page"
        v-model:page-size="pageSize"
        :total="total"
        :show-size-changer="false"
        compact
        @change="refresh"
      />
    </div>
  </BaseDialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import type {
  AdminEmailDelivery,
  AdminEmailDeliveryPage,
  AdminNotification,
  EmailStats,
} from "@/composables/useAdminNotifications";
import { t, tEnum } from "@/i18n";
import { formatShortDateTime } from "@/lib/formatTime";

const props = defineProps<{
  open: boolean;
  announcement: AdminNotification | null;
  loadEmails: (
    id: string,
    params: { status?: string; page: number; pageSize: number },
  ) => Promise<AdminEmailDeliveryPage>;
  retryFailedEmails: (id: string) => Promise<number>;
}>();

const emit = defineEmits<{
  close: [];
  retried: [count: number];
}>();

const emptyStats = (): EmailStats => ({
  total: 0,
  pending: 0,
  sending: 0,
  sent: 0,
  failed: 0,
  skipped: 0,
});

const items = ref<AdminEmailDelivery[]>([]);
const total = ref(0);
const stats = ref<EmailStats>(emptyStats());
const statusFilter = ref("");
const page = ref(1);
const pageSize = ref(15);
const loading = ref(false);
const retrying = ref(false);
const error = ref("");
let fetchSeq = 0;

const chips = computed(() => [
  { status: "", label: t("common.all"), count: stats.value.total },
  { status: "sent", label: t("admin.notifications.emailStatus.sent"), count: stats.value.sent },
  { status: "failed", label: t("admin.notifications.emailStatus.failed"), count: stats.value.failed },
  {
    status: "pending",
    label: t("admin.notifications.emailStatus.pending"),
    count: stats.value.pending,
  },
  {
    status: "sending",
    label: t("admin.notifications.emailStatus.sending"),
    count: stats.value.sending,
  },
  {
    status: "skipped",
    label: t("admin.notifications.emailStatus.skipped"),
    count: stats.value.skipped,
  },
]);

async function refresh() {
  if (!props.announcement || !props.open) return;
  const seq = ++fetchSeq;
  loading.value = true;
  error.value = "";
  try {
    const res = await props.loadEmails(props.announcement.id, {
      status: statusFilter.value || undefined,
      page: page.value,
      pageSize: pageSize.value,
    });
    if (seq !== fetchSeq || !props.open) return;
    if (res.items.length === 0 && res.total > 0 && page.value > 1) {
      page.value = Math.max(1, Math.ceil(res.total / pageSize.value));
      void refresh();
      return;
    }
    items.value = res.items;
    total.value = res.total;
    stats.value = res.stats;
  } catch (exc) {
    if (seq === fetchSeq && props.open) {
      error.value = exc instanceof Error ? exc.message : t("common.error.load");
    }
  } finally {
    if (seq === fetchSeq) loading.value = false;
  }
}

function setStatus(next: string) {
  if (statusFilter.value === next) return;
  statusFilter.value = next;
  page.value = 1;
  void refresh();
}

async function onRetry() {
  if (!props.announcement || retrying.value) return;
  retrying.value = true;
  error.value = "";
  try {
    const count = await props.retryFailedEmails(props.announcement.id);
    emit("retried", count);
    await refresh();
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("common.error.update");
  } finally {
    retrying.value = false;
  }
}

watch(
  () => [props.open, props.announcement?.id] as const,
  ([open]) => {
    fetchSeq += 1;
    if (!open) {
      loading.value = false;
      items.value = [];
      total.value = 0;
      stats.value = emptyStats();
      error.value = "";
      return;
    }
    statusFilter.value = "";
    page.value = 1;
    void refresh();
  },
);
</script>

<style scoped>
.ntf-emails-dialog :deep(.dialog-lg) {
  width: min(820px, 95vw);
  max-height: 86vh;
}

.emails-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.emails-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.stats-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.stat-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg);
  color: var(--ink-2);
  font: inherit;
  font-size: 0.78rem;
  cursor: pointer;
}

.stat-chip.active {
  border-color: var(--ink);
  background: var(--surface-2);
  color: var(--ink);
}

.st-tag {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 0.72rem;
  font-weight: 600;
  background: var(--surface-2);
  color: var(--ink-2);
}

.st-tag[data-status="sent"] {
  background: var(--ok-soft, #dcfce7);
  color: var(--ok, #16a34a);
}

.st-tag[data-status="failed"] {
  background: var(--err-soft, #fee2e2);
  color: var(--err, #dc2626);
}

.st-tag[data-status="pending"],
.st-tag[data-status="sending"] {
  background: var(--warn-soft, #fef3c7);
  color: var(--warn, #d97706);
}

.cell-err {
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 0.8rem;
}

.num {
  font-variant-numeric: tabular-nums;
}

.muted {
  color: var(--muted);
}

.err {
  margin: 0;
  color: var(--err);
  font-size: 0.84rem;
}
</style>
