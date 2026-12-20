<template>
  <section class="reg">
    <div v-if="error" class="reg-error" role="alert">
      <span>{{ error }}</span>
      <button v-if="!ready || (mode === 'invite_only' && !invitesLoaded)" type="button" class="act-btn" :disabled="busy" @click="retryPanel">
        {{ t("common.retry") }}
      </button>
    </div>

    <section class="policy">
      <label class="atlas-label policy-mode">
        {{ t("admin.users.registrationMode") }}
        <AtlasSelect
          :model-value="mode || null"
          :options="modeOptions"
          :disabled="busy || !ready"
          :placeholder="busy ? t('common.loading') : '—'"
          :aria-label="t('admin.users.registrationMode')"
          size="sm"
          @update:model-value="setMode"
        />
      </label>
    </section>

    <template v-if="ready && mode === 'invite_only'">
      <section class="issue">
        <h4 class="issue-title">{{ t("admin.users.issueTitle") }}</h4>
        <form class="issue-form" @submit.prevent="create">
          <label class="atlas-label">
            {{ t("admin.users.inviteLabel") }}
            <input
              v-model="form.label"
              class="atlas-input"
              maxlength="100"
              required
              :placeholder="t('admin.users.inviteLabelPlaceholder')"
              :disabled="busy"
            />
          </label>
          <label class="atlas-label">
            {{ t("admin.users.inviteUses") }}
            <span class="num-field">
              <input
                v-model.number="form.max_uses"
                class="atlas-input"
                type="number"
                min="1"
                max="10000"
                required
                :disabled="busy"
              />
              <span>{{ t("admin.users.inviteUsesUnit") }}</span>
            </span>
          </label>
          <label class="atlas-label">
            {{ t("admin.users.inviteDays") }}
            <span class="num-field">
              <input
                v-model.number="form.ttl_days"
                class="atlas-input"
                type="number"
                min="1"
                max="90"
                required
                :disabled="busy"
              />
              <span>{{ t("admin.users.dayUnit") }}</span>
            </span>
          </label>
          <button class="atlas-btn atlas-btn-primary" type="submit" :disabled="busy">
            {{ t("admin.users.createInvite") }}
          </button>
        </form>
      </section>

      <section class="list-block">
        <header class="list-bar">
          <div class="list-title">
            <h4>{{ t("admin.users.inviteSection") }}</h4>
            <span class="count-badge">{{ filtered.length }}</span>
          </div>
          <AtlasSearch v-model="query" class="list-search" :placeholder="t('admin.users.searchInvites')" />
        </header>

        <AtlasTable class="invite-table" fill :empty="invitesLoaded && !paged.length">
          <template #empty>
            <div class="empty-state">
              <AtlasIcon name="i-shield" size="lg" />
              <strong>{{ query.trim() ? t("admin.users.noInviteMatch") : t("admin.users.noInvites") }}</strong>
            </div>
          </template>
          <template #head>
            <tr>
              <th>{{ t("admin.users.inviteLabel") }}</th>
              <th>{{ t("admin.users.colCode") }}</th>
              <th>{{ t("admin.users.colSeats") }}</th>
              <th>{{ t("admin.users.colExpires") }}</th>
              <th>{{ t("admin.users.colStatus") }}</th>
              <th class="col-actions">{{ t("agents.colActions") }}</th>
            </tr>
          </template>
          <template v-for="invite in paged" :key="invite.id">
            <tr :data-revoked="invite.revoked ? 'true' : 'false'">
              <td class="cell-note" :title="invite.label">{{ invite.label }}</td>
              <td class="cell-code">
                <code :title="invite.token || ''">{{ invite.token || "—" }}</code>
              </td>
              <td class="cell-num">
                {{ t("admin.users.seatRatio", { used: invite.uses, max: invite.max_uses }) }}
              </td>
              <td class="cell-date">{{ formatShortDateTime(invite.expires_at * 1000) }}</td>
              <td>
                <span class="status-pill" :data-state="statusKey(invite)">
                  <span class="status-dot" />{{ statusLabel(invite) }}
                </span>
              </td>
              <td class="col-actions">
                <div class="actions">
                  <template v-if="canShare(invite)">
                    <button type="button" class="act-btn" @click="copy(invite, 'link')">
                      {{ copiedId === invite.id && copiedKind === "link" ? t("common.copied") : t("admin.users.copyLink") }}
                    </button>
                    <button type="button" class="act-btn" @click="copy(invite, 'code')">
                      {{ copiedId === invite.id && copiedKind === "code" ? t("common.copied") : t("admin.users.copyCode") }}
                    </button>
                  </template>
                  <button
                    v-if="invite.uses"
                    type="button"
                    class="act-btn"
                    :aria-expanded="openRedemptions === invite.id"
                    @click="toggleRedemptions(invite.id)"
                  >
                    {{ t("admin.users.inviteRedemptions") }}
                  </button>
                  <button
                    v-if="!invite.revoked"
                    type="button"
                    class="act-btn danger"
                    :disabled="busy"
                    @click="revoke(invite.id)"
                  >
                    {{ t("admin.users.revokeInvite") }}
                  </button>
                </div>
              </td>
            </tr>
            <tr v-if="openRedemptions === invite.id" class="detail-row">
              <td colspan="6">
                <p v-if="!redemptions.length" class="detail-empty">{{ t("admin.users.noRedemptions") }}</p>
                <table v-else class="detail-table">
                  <thead>
                    <tr>
                      <th>{{ t("admin.users.redemptionUser") }}</th>
                      <th>{{ t("admin.users.redemptionTime") }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="row in redemptions" :key="`${row.user_id}-${row.created_at}`">
                      <td>{{ adminUserName(row) }}</td>
                      <td>{{ formatDateTime(row.created_at) }}</td>
                    </tr>
                  </tbody>
                </table>
              </td>
            </tr>
          </template>
        </AtlasTable>

        <AtlasPagination
          v-model:page="page"
          v-model:page-size="pageSize"
          :total="filtered.length"
          :page-size-options="[10, 20, 50]"
        />
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { apiFetch } from "@/api/client";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { formatApiError } from "@/composables/useAuth";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import { formatDateTime, formatShortDateTime } from "@/lib/formatTime";
import { copyTextToClipboard } from "@/utils/clipboard";

type Mode = "open" | "invite_only" | "closed";
type InviteStatus = "revoked" | "expired" | "full" | "used" | "unused";
type Invite = {
  id: string;
  token: string | null;
  label: string;
  uses: number;
  max_uses: number;
  expires_at: number;
  revoked: boolean;
};
type Redemption = { user_id: string; username?: string | null; nickname?: string | null; created_at: string };

const adminConfig = useAdminConfig();
const modes: Mode[] = ["open", "invite_only", "closed"];
const mode = ref<Mode | "">("");
const ready = ref(false);
const invitesLoaded = ref(false);
const modeOptions = computed(() => modes.map((value) => ({ value, label: t(`admin.users.mode.${value}`) })));
const items = ref<Invite[]>([]);
const form = ref({ label: "", max_uses: 1, ttl_days: 7 });
const query = ref("");
const page = ref(1);
const pageSize = ref(10);
const redemptions = ref<Redemption[]>([]);
const openRedemptions = ref("");
const busy = ref(false);
const error = ref("");
const copiedId = ref("");
const copiedKind = ref<"link" | "code" | "">("");
const base = "/api/auth/admin/registration-invites";

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  if (!q) return items.value;
  return items.value.filter(
    (invite) => invite.label.toLowerCase().includes(q) || (invite.token || "").toLowerCase().includes(q),
  );
});
const paged = computed(() => {
  const start = (page.value - 1) * pageSize.value;
  return filtered.value.slice(start, start + pageSize.value);
});

watch(query, () => {
  page.value = 1;
});
watch(pageSize, () => {
  page.value = 1;
});
watch(filtered, () => {
  const max = Math.max(1, Math.ceil(filtered.value.length / pageSize.value));
  if (page.value > max) page.value = max;
});

function failure(data: { detail?: unknown }, method: string) {
  return formatApiError(data.detail, t(method === "GET" ? "common.error.load" : "common.error.save"));
}
async function request(url: string, method = "GET", body?: object) {
  const response = await apiFetch(url, {
    method,
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(failure(data, method));
  return data;
}
function inviteLink(token: string) {
  const url = new URL("/login", window.location.origin);
  url.searchParams.set("invite", token);
  return url.toString();
}
function statusKey(invite: Invite): InviteStatus {
  if (invite.revoked) return "revoked";
  if (invite.expires_at * 1000 <= Date.now()) return "expired";
  if (invite.uses >= invite.max_uses) return "full";
  if (invite.uses > 0) return "used";
  return "unused";
}
function statusLabel(invite: Invite) {
  const key = statusKey(invite);
  if (key === "revoked") return t("admin.users.inviteRevoked");
  if (key === "expired") return t("admin.users.statusExpired");
  if (key === "full") return t("admin.users.statusFull");
  if (key === "used") return t("admin.users.statusUsed");
  return t("admin.users.statusUnused");
}
function canShare(invite: Invite) {
  return Boolean(invite.token) && statusKey(invite) !== "revoked" && statusKey(invite) !== "expired";
}
async function loadInvites() {
  const data = await request(base);
  items.value = (data.items || []).map((row: Invite) => ({ ...row, revoked: Boolean(row.revoked) }));
  invitesLoaded.value = true;
}
async function loadMode() {
  const ok = await adminConfig.load({ force: true, silent: adminConfig.loaded.value });
  if (!ok && !adminConfig.loaded.value) {
    throw new Error(adminConfig.error.value || t("common.error.load"));
  }
  const raw = adminConfig.effective.value["auth.registration_mode"];
  mode.value = raw === "open" ? "open" : raw === "invite_only" ? "invite_only" : "closed";
}
async function init() {
  busy.value = true;
  error.value = "";
  try {
    await loadMode();
    ready.value = true;
    if (mode.value === "invite_only") {
      invitesLoaded.value = false;
      await loadInvites();
    } else {
      invitesLoaded.value = true;
    }
  } catch (e) {
    if (!ready.value) mode.value = "";
    error.value = e instanceof Error ? e.message : t("common.error.load");
  } finally {
    busy.value = false;
  }
}
async function retryPanel() {
  if (!ready.value) {
    await init();
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    await loadInvites();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("common.error.load");
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  void init();
});
function asMode(value: string): Mode | null {
  return modes.includes(value as Mode) ? (value as Mode) : null;
}
async function setMode(value: string) {
  const next = asMode(value);
  if (!next || next === mode.value || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    const result = await adminConfig.save("auth.registration_mode", next);
    if (result.aborted) return;
    mode.value = next;
    if (next === "invite_only") {
      invitesLoaded.value = false;
      await loadInvites();
    } else {
      invitesLoaded.value = true;
      openRedemptions.value = "";
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("common.error.save");
  } finally {
    busy.value = false;
  }
}
async function create() {
  busy.value = true;
  error.value = "";
  try {
    await request(base, "POST", {
      label: form.value.label,
      max_uses: form.value.max_uses,
      ttl_days: form.value.ttl_days,
    });
    form.value.label = "";
    query.value = "";
    page.value = 1;
    await loadInvites();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("common.error.save");
  } finally {
    busy.value = false;
  }
}
async function revoke(id: string) {
  busy.value = true;
  error.value = "";
  try {
    await request(`${base}/${id}`, "DELETE");
    if (openRedemptions.value === id) openRedemptions.value = "";
    await loadInvites();
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("common.error.save");
  } finally {
    busy.value = false;
  }
}
async function copy(invite: Invite, kind: "link" | "code") {
  if (!invite.token) return;
  error.value = "";
  const text = kind === "link" ? inviteLink(invite.token) : invite.token;
  const ok = await copyTextToClipboard(text);
  if (!ok) {
    error.value = t("admin.users.inviteManualCopy");
    return;
  }
  copiedId.value = invite.id;
  copiedKind.value = kind;
}
async function toggleRedemptions(id: string) {
  if (openRedemptions.value === id) {
    openRedemptions.value = "";
    return;
  }
  error.value = "";
  try {
    redemptions.value = (await request(`${base}/${id}/redemptions`)).items || [];
    openRedemptions.value = id;
  } catch (e) {
    error.value = e instanceof Error ? e.message : t("common.error.load");
  }
}
</script>

<style scoped>
.reg {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 0;
  color: var(--ink);
}
.reg-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 10px 14px;
  border-radius: 8px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 0.82rem;
}
.policy,
.issue {
  flex: none;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--bg);
  padding: 14px 16px;
}
.policy {
  display: grid;
  width: min(100%, 240px);
}
.policy-mode :deep(.size-sm .atlas-select-trigger) {
  height: 36px;
  min-height: 36px;
  padding: 0 12px 0 14px;
  font-size: 13px;
  box-sizing: border-box;
}
.issue {
  display: grid;
  gap: 12px;
}
.issue-title,
.list-title h4 {
  margin: 0;
  font-size: 0.92rem;
  font-weight: 650;
  letter-spacing: -0.02em;
}
.issue-form {
  display: grid;
  grid-template-columns: minmax(160px, 1.4fr) 148px 148px auto;
  gap: 12px;
  align-items: end;
}
.issue-form .atlas-input {
  height: 36px;
  min-height: 36px;
  box-sizing: border-box;
  padding: 0 14px;
  font-size: 13px;
}
.issue-form .atlas-btn {
  height: 36px;
  min-height: 36px;
  padding: 0 16px;
  font-size: 13px;
  white-space: nowrap;
}
.num-field {
  display: flex;
  align-items: center;
  gap: 8px;
}
.num-field .atlas-input {
  width: 72px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.num-field > span {
  color: var(--muted);
  font-size: 0.78rem;
  font-weight: 450;
}
.list-block {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.list-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex: none;
}
.list-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.count-badge {
  background: var(--surface-2);
  color: var(--muted);
  border-radius: var(--r-pill, 999px);
  padding: 2px 9px;
  font-size: 12px;
  font-weight: 550;
  font-variant-numeric: tabular-nums;
}
.list-search {
  width: min(100%, 280px);
  flex: none;
}
.invite-table {
  min-height: 180px;
  max-height: min(46vh, 460px);
}
.col-actions {
  width: 1%;
  white-space: nowrap;
}
.cell-note {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 550;
}
tr[data-revoked="true"] .cell-note,
tr[data-revoked="true"] .cell-code {
  color: var(--muted);
}
.cell-code code {
  display: inline-block;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: bottom;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.78rem;
  letter-spacing: 0.04em;
}
.cell-num,
.cell-date {
  color: var(--ink-2);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 500;
  padding: 3px 10px;
  border-radius: var(--r-pill, 999px);
  line-height: 1.4;
  white-space: nowrap;
}
.status-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}
.status-pill[data-state="unused"] {
  color: var(--muted);
  background: var(--surface-2);
}
.status-pill[data-state="used"] {
  color: var(--ok);
  background: var(--ok-soft);
}
.status-pill[data-state="full"],
.status-pill[data-state="expired"] {
  color: var(--ink-2);
  background: var(--surface-2);
}
.status-pill[data-state="revoked"] {
  color: var(--err);
  background: var(--err-soft);
}
.actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.detail-row td {
  padding-top: 8px;
  padding-bottom: 12px;
}
.detail-empty {
  margin: 0;
  color: var(--muted);
  font-size: 0.78rem;
}
.detail-table {
  width: min(100%, 420px);
  border-collapse: collapse;
}
.detail-table th,
.detail-table td {
  padding: 6px 10px 6px 0;
  border: 0;
  background: transparent;
  font-size: 0.78rem;
  text-align: left;
}
.detail-table th {
  position: static;
  color: var(--muted);
  font-weight: 550;
}
.reg :deep(.atlas-pagination) {
  flex: none;
  margin: 0;
  font-variant-numeric: tabular-nums;
}
.empty-state {
  flex: 1;
  min-height: 180px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--muted);
  padding: 28px;
  text-align: center;
}
.empty-state strong {
  max-width: 36rem;
  color: var(--ink-2);
  font-size: 0.86rem;
  font-weight: 550;
  line-height: 1.5;
}
@media (max-width: 860px) {
  .policy,
  .issue-form {
    grid-template-columns: 1fr;
  }
  .list-bar {
    align-items: stretch;
    flex-direction: column;
  }
  .list-search {
    width: 100%;
  }
}
</style>
