<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import ComputeHostDrawer from "@/components/ComputeHostDrawer.vue";
import ComputeHostModal from "@/components/ComputeHostModal.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import StatusMorphIcon from "@/components/common/StatusMorphIcon.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import {
  probeComputeHost,
  useResourceCatalog,
  type ResourceBinding,
} from "@/composables/useResourceCatalog";
import { useToast } from "@/composables/useToast";
import { t, tEnum } from "@/i18n";
import { hostAuthType, hostEndpoint, hostHardwareChips } from "@/lib/computeHostFormat";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const toast = useToast();

const catalog = useResourceCatalog();

const search = ref("");
const modalOpen = ref(false);
const editingHost = ref<ResourceBinding | null>(null);
const selectedId = ref<string | null>(null);
const openMenuId = ref<string | null>(null);
const pendingDelete = ref<ResourceBinding | null>(null);
const deletingId = ref<string | null>(null);
const rowProbeState = ref<Record<string, "loading" | "success" | "error">>({});

const hosts = computed(() => catalog.resources.value);
const loading = computed(() => catalog.loading.value);
const error = computed(() => catalog.error.value);

const filteredHosts = computed(() => {
  const q = search.value.trim().toLowerCase();
  if (!q) return hosts.value;
  return hosts.value.filter((item) => {
    const hay = [item.name, hostEndpoint(item)].join(" ").toLowerCase();
    return hay.includes(q);
  });
});

const selectedHost = computed(() => {
  if (!selectedId.value) return null;
  return hosts.value.find((h) => h.id === selectedId.value) ?? null;
});

async function reload() {
  await catalog.fetchResources({ scope_type: "user", kind: "compute_host" });
}

function handleDocClick(event: MouseEvent) {
  if (!openMenuId.value) return;
  const target = event.target as HTMLElement;
  if (target.closest(".row-menu-wrap")) return;
  openMenuId.value = null;
}

function toggleMenu(id: string) {
  openMenuId.value = openMenuId.value === id ? null : id;
}

function menuItems(): AtlasMenuItem[] {
  return [
    { id: "probe", icon: "i-refresh", label: t("portal.computeHosts.testConn") },
    { id: "edit", icon: "i-pencil", label: t("common.edit") },
    { id: "delete", icon: "i-trash", label: t("common.delete"), danger: true, separator: true },
  ];
}

async function onMenuSelect(host: ResourceBinding, action: string) {
  openMenuId.value = null;
  if (action === "probe") {
    await quickProbe(host);
  } else if (action === "edit") {
    openEdit(host);
  } else if (action === "delete") {
    pendingDelete.value = host;
  }
}

async function quickProbe(host: ResourceBinding) {
  rowProbeState.value = { ...rowProbeState.value, [host.id]: "loading" };
  try {
    const res = await probeComputeHost(host.id, { trustOnFirstUse: false });
    upsertHost(res.resource);
    rowProbeState.value = { ...rowProbeState.value, [host.id]: "success" };
    toast.success(t("resources.computeHost.probeOk"));
    setTimeout(() => {
      const next = { ...rowProbeState.value };
      delete next[host.id];
      rowProbeState.value = next;
    }, 1800);
  } catch (exc) {
    const typed = exc as Error & { code?: string };
    const next = { ...rowProbeState.value };
    if (typed.code === "host_key_untrusted") {
      delete next[host.id];
      rowProbeState.value = next;
      selectedId.value = host.id;
      return;
    }
    next[host.id] = "error";
    rowProbeState.value = next;
    toast.danger(typed.message || String(exc));
    setTimeout(() => {
      const cleaned = { ...rowProbeState.value };
      delete cleaned[host.id];
      rowProbeState.value = cleaned;
    }, 2200);
  }
}

function openCreate() {
  editingHost.value = null;
  modalOpen.value = true;
}

function openEdit(host: ResourceBinding) {
  selectedId.value = null;
  editingHost.value = host;
  modalOpen.value = true;
}

function upsertHost(updated: ResourceBinding) {
  const idx = catalog.resources.value.findIndex((r) => r.id === updated.id);
  if (idx >= 0) {
    catalog.resources.value.splice(idx, 1, updated);
    return;
  }
  catalog.resources.value.unshift(updated);
}

async function confirmDelete() {
  const target = pendingDelete.value;
  if (!target) return;
  deletingId.value = target.id;
  try {
    const ok = await catalog.deleteResource(target.id);
    if (ok && selectedId.value === target.id) {
      selectedId.value = null;
    }
  } finally {
    deletingId.value = null;
    pendingDelete.value = null;
  }
}

onMounted(() => {
  document.addEventListener("click", handleDocClick);
  void reload();
});

onUnmounted(() => {
  document.removeEventListener("click", handleDocClick);
});
</script>

<template>
  <main class="main">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <div class="ch-head-copy">
            <h1>{{ t("portal.computeHosts.title") }}</h1>
            <p class="ch-subtitle">{{ t("portal.computeHosts.subtitle") }}</p>
          </div>
          <div class="ch-head-actions">
            <AtlasSearch
              v-model="search"
              class="ch-search"
              :placeholder="t('portal.computeHosts.searchPlaceholder')"
            />
            <button type="button" class="btn primary pill" @click="openCreate">
              <AtlasIcon name="i-plus" size="sm" />
              {{ t("portal.computeHosts.create") }}
            </button>
          </div>
        </div>
      </div>

      <div class="wrap">
        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading && !hosts.length" class="state">
          {{ t("common.loading") }}
        </div>
        <div v-else-if="!filteredHosts.length" class="ch-empty">
          <AtlasIcon name="i-compute-host" size="lg" />
          <span>{{ t("portal.computeHosts.emptyMine") }}</span>
          <button
            v-if="!search.trim()"
            type="button"
            class="btn pill"
            @click="openCreate"
          >
            <AtlasIcon name="i-plus" size="sm" />
            {{ t("portal.computeHosts.create") }}
          </button>
        </div>

        <div v-else class="atlas-table-root ch-table-root">
          <table class="data-table">
            <thead>
              <tr>
                <th>{{ t("portal.computeHosts.colHost") }}</th>
                <th>{{ t("portal.computeHosts.colConn") }}</th>
                <th>{{ t("portal.computeHosts.colSpecs") }}</th>
                <th>{{ t("portal.computeHosts.colStatus") }}</th>
                <th class="col-actions">{{ t("portal.computeHosts.colActions") }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="host in filteredHosts"
                :key="host.id"
                class="ch-row"
                tabindex="0"
                @click="selectedId = host.id"
                @keydown.enter.self="selectedId = host.id"
              >
                <td>
                  <div class="ch-cell-host">
                    <span
                      class="dot"
                      :class="{
                        ok: host.health_status === 'ok',
                        warn: host.health_status === 'degraded',
                        err: host.health_status === 'error',
                      }"
                    />
                    <strong class="ch-host-name">{{ host.name }}</strong>
                  </div>
                </td>

                <td>
                  <div class="ch-cell-conn">
                    <code class="ch-mono">{{ hostEndpoint(host) }}</code>
                    <AtlasIcon
                      :name="hostAuthType(host) === 'password' ? 'i-lock' : 'i-shield'"
                      size="sm"
                      class="ch-auth-ico"
                    />
                  </div>
                </td>

                <td>
                  <div class="ch-cell-specs">
                    <template v-if="hostHardwareChips(host).length">
                      <span v-for="chip in hostHardwareChips(host)" :key="chip" class="ch-spec-pill">
                        {{ chip }}
                      </span>
                    </template>
                    <span v-else class="ch-muted">—</span>
                  </div>
                </td>

                <td>
                  <div class="ch-cell-status">
                    <StatusMorphIcon
                      v-if="rowProbeState[host.id]"
                      :state="rowProbeState[host.id]"
                      :size="14"
                    />
                    <span class="ch-status-label" :class="`is-${host.health_status}`">
                      {{ tEnum("enums.health", host.health_status) }}
                    </span>
                  </div>
                </td>

                <td class="col-actions" @click.stop>
                  <div class="row-menu-wrap">
                    <button
                      type="button"
                      class="row-dots"
                      :aria-label="t('portal.projects.menuLabel')"
                      @click="toggleMenu(host.id)"
                    >
                      <AtlasIcon name="i-dots" size="sm" />
                    </button>
                    <div v-if="openMenuId === host.id" class="row-menu-pop">
                      <AtlasMenu :items="menuItems()" @select="(id) => onMenuSelect(host, id)" />
                    </div>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <ComputeHostModal
      :open="modalOpen"
      :editing="editingHost"
      :current-user-id="auth.userId || ''"
      @close="modalOpen = false"
      @saved="upsertHost"
    />

    <ComputeHostDrawer
      :resource="selectedHost"
      @close="selectedId = null"
      @updated="upsertHost"
      @edit="openEdit"
      @delete="(host) => (pendingDelete = host)"
    />

    <AtlasAlertDialog
      :open="pendingDelete != null"
      :title="t('common.confirmDelete')"
      status="danger"
      confirm-variant="danger"
      :confirm-label="t('common.delete')"
      :cancel-label="t('common.cancel')"
      :busy="deletingId != null"
      dismissible
      @cancel="pendingDelete = null"
      @confirm="confirmDelete"
    >
      <p>{{ pendingDelete ? t("resources.deleteConfirm", { name: pendingDelete.name }) : "" }}</p>
    </AtlasAlertDialog>
  </main>
</template>

<style scoped>
.ch-head-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ch-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
  line-height: 1.5;
}

.ch-head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.ch-search {
  width: 240px;
}

.ch-empty {
  border: 1px solid var(--line);
  border-radius: var(--r-xl);
  padding: 56px 24px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  color: var(--muted);
  font-size: 13.5px;
}

.ch-table-root {
  overflow: visible;
}

.ch-table-root th {
  text-align: left;
}

.ch-table-root th.col-actions,
.ch-table-root td.col-actions {
  width: 68px;
  text-align: right;
}

.ch-row {
  cursor: pointer;
}

.ch-cell-host {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ch-host-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ch-cell-conn {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--ink-2);
}

.ch-mono {
  font-family: var(--mono);
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ch-auth-ico {
  color: var(--muted-2);
  flex: none;
}

.ch-cell-specs {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.ch-spec-pill {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: var(--r-pill);
  background: var(--surface-2);
  color: var(--ink-2);
}

.ch-muted {
  color: var(--muted-2);
  font-size: 12.5px;
}

.ch-cell-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.ch-status-label {
  font-size: 13px;
  color: var(--muted);
}
.ch-status-label.is-ok {
  color: var(--ok);
}
.ch-status-label.is-degraded {
  color: var(--warn);
}
.ch-status-label.is-error {
  color: var(--err);
}

.row-menu-wrap {
  position: relative;
  display: inline-flex;
  justify-content: flex-end;
}

.row-dots {
  width: 30px;
  height: 30px;
  border-radius: var(--r-pill);
  border: 0;
  background: transparent;
  color: var(--muted);
  display: grid;
  place-items: center;
  cursor: pointer;
}
.row-dots:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.row-menu-pop {
  position: absolute;
  top: 34px;
  right: 0;
  z-index: 40;
}
</style>
