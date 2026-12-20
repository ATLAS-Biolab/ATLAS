<template>
  <section class="account-data">
    <p>{{ t('portal.accountData.scopeHint') }}</p>
    <p class="atlas-hint">{{ t('portal.accountData.privateHint') }}</p>
    <div class="actions">
      <button type="button" class="atlas-btn atlas-btn-secondary" :disabled="busy" @click="createExport()">{{ t('portal.accountData.create') }}</button>
      <button type="button" class="atlas-btn atlas-btn-secondary" :disabled="busy" @click="linksOpen = true">{{ t('portal.accountData.sharedLinks') }}</button>
      <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" @click="openDeletion">{{ t('portal.accountData.deleteAccount') }}</button>
    </div>
    <ul class="exports">
      <li v-for="item in exports" :key="item.id">
        <span>{{ item.state === 'ready' ? t('portal.accountData.ready') : t('portal.accountData.building') }} · {{ formatDateTime(new Date(item.expires_at * 1000).toISOString()) }}</span>
        <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy || item.state !== 'ready'" @click="download(item.id)">{{ t('portal.accountData.download') }}</button>
        <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" @click="remove(item.id)">{{ t('common.delete') }}</button>
      </li>
    </ul>
    <div v-if="mode === 'delete' && preview" class="deletion-preview">
      <h4>{{ t('portal.accountData.impact') }}</h4>
      <p>{{ t('portal.accountData.counts', { projects: preview.memberships.length, snapshots: preview.snapshots.length, files: preview.shared_files, published: preview.published_contributions }) }}</p>
      <p class="atlas-hint">{{ t('portal.accountData.retained') }}</p>
      <p class="atlas-hint">{{ t('portal.accountData.noGrace') }}</p>
      <p v-if="preview.last_admin" role="alert">{{ t('common.error.auth.last_active_admin') }}</p>
      <template v-if="preview.owned_projects.length">
        <p role="alert">{{ t('common.error.auth.account_owns_projects') }}</p>
        <ul><li v-for="project in preview.owned_projects" :key="project.id">{{ project.name }}</li></ul>
      </template>
      <p v-if="preview.active_work" role="alert">{{ t('common.error.auth.account_work_active') }}</p>
      <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" @click="openDeletion">{{ t('portal.accountData.refreshPreview') }}</button>
    </div>
    <form v-if="mode === 'delete' && status && preview?.can_delete" @submit.prevent="submit">
      <p>{{ t('portal.accountData.verifyHint') }}</p>
      <template v-if="mode === 'delete'">
        <label class="atlas-label">{{ t('portal.accountData.confirmName', { username: preview?.username }) }}<input v-model="confirmation" class="atlas-input" autocomplete="off" required :disabled="busy" /></label>
        <label class="ack"><input v-model="acknowledge" type="checkbox" required :disabled="busy" />{{ t('portal.accountData.acknowledge') }}</label>
      </template>
      <button v-if="status.has_password && status.email_verified" type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" @click="emailProof = !emailProof; challenge = ''; code = ''; password = ''">{{ t(emailProof ? 'portal.login.passwordLogin' : 'portal.security.emailVerification') }}</button>
      <label v-if="!emailProof" class="atlas-label">{{ t('portal.settings.changePassword.current') }}<input v-model="password" class="atlas-input" type="password" autocomplete="current-password" maxlength="128" required :disabled="busy" /></label>
      <template v-else>
        <label class="atlas-label">{{ t('portal.login.code') }}
          <span class="code-field">
            <input v-model="code" class="atlas-input" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required :disabled="busy" />
            <button type="button" class="send-code" :disabled="busy || cooldown > 0 || !status.email_verified" @click="sendCode">{{ cooldown > 0 ? t('portal.login.resendIn', { seconds: cooldown }) : t('portal.login.sendCode') }}</button>
          </span>
        </label>
      </template>
      <button class="atlas-btn" :class="mode === 'delete' ? 'danger' : 'atlas-btn-primary'" :disabled="busy || (mode === 'delete' && (!acknowledge || confirmation !== preview?.username))">{{ t('portal.accountData.finalDelete') }}</button>
    </form>
    <p v-if="busy" role="status">{{ t('portal.accountData.working') }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <SnapshotLinksDialog :open="linksOpen" @close="linksOpen = false" />
  </section>
</template>
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import SnapshotLinksDialog from '@/components/SnapshotLinksDialog.vue';
import { useAuthStore } from '@/stores/auth';
import { accountAccessRequest as api } from '@/composables/useAccountAccess';
import { apiFetch } from "@/api/client";
import { formatApiError } from '@/composables/useAuth';
import { formatDateTime } from '@/lib/formatTime';
import { t } from '@/i18n';
interface ExportItem { id: string; state: string; expires_at: number; size_bytes: number }
interface Preview { fingerprint: string; username: string; memberships: { id: string }[]; owned_projects: { id: string; name: string }[]; snapshots: { id: string }[]; shared_files: number; published_contributions: number; last_admin: boolean; active_work: number; can_delete: boolean }
const emit = defineEmits<{ busy: [value: boolean]; deleted: [] }>();
const router = useRouter(), auth = useAuthStore();
const exports = ref<ExportItem[]>([]), preview = ref<Preview | null>(null);
const status = ref<{ has_password: boolean; email_verified: boolean } | null>(null);
const mode = ref<'' | 'delete'>('');
const password = ref(''), code = ref(''), challenge = ref(''), confirmation = ref('');
const acknowledge = ref(false), emailProof = ref(false), busy = ref(false), notice = ref(''), error = ref(''), cooldown = ref(0);
const linksOpen = ref(false);
const purpose = 'account_delete';
const target = computed(() => preview.value?.fingerprint || '');
let deadline = 0, timer: ReturnType<typeof setInterval> | undefined;
watch(busy, value => emit('busy', value), { flush: 'sync' });
function clearProof() { password.value = ''; code.value = ''; challenge.value = ''; acknowledge.value = false; confirmation.value = ''; }
function select(value: 'delete') { clearProof(); mode.value = value; error.value = ''; notice.value = ''; }
async function run(task: () => Promise<void>) { if (busy.value) return; busy.value = true; error.value = ''; try { await task(); } catch (e) { error.value = e instanceof Error ? e.message : t('common.error.save'); } finally { busy.value = false; } }
async function loadExports() { exports.value = (await api('account/exports')).items; }
function openDeletion() { select('delete'); preview.value = null; return run(async () => { preview.value = await api('account/deletion-preview'); }); }
function sendCode() { return run(async () => { const result = await api('security/reauth-code', { purpose, target: target.value }); challenge.value = result.challenge_id; cooldown.value = result.retry_after; deadline = Date.now() + cooldown.value * 1000; }); }
function remove(id: string) { return run(async () => { const response = await apiFetch(`/api/auth/account/exports/${encodeURIComponent(id)}`, { method: 'DELETE', }); if (!response.ok) throw new Error(t('common.error.save')); await loadExports(); }); }
function submit() { return run(async () => {
  const receipt = await api('security/reauthenticate', { purpose, target: target.value, ...(emailProof.value ? { challenge_id: challenge.value, code: code.value } : { password: password.value }) });
  password.value = ''; code.value = '';
    await api('account/deletion', { reauth_token: receipt.reauth_token, fingerprint: preview.value!.fingerprint, confirmation: confirmation.value, acknowledge_irreversible: acknowledge.value });
    auth.clear(); emit('deleted'); await router.replace('/login?account_deleted=1');
  mode.value = ''; clearProof();
}); }
function createExport() { return run(async () => {
  await api('account/exports', {}); await loadExports(); notice.value = t('portal.accountData.created');
}); }
function download(id: string) { return run(async () => {
  const response = await apiFetch(`/api/auth/account/exports/${encodeURIComponent(id)}/download`, { method: 'POST', });
  if (!response.ok) { const data = await response.json(); throw new Error(formatApiError(data.detail, t('common.error.load'))); }
  const blob = await response.blob(), url = URL.createObjectURL(blob), link = document.createElement('a');
  link.href = url; link.download = 'atlas-account.zip'; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}); }
onMounted(() => {
  timer = setInterval(() => { cooldown.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000)); }, 250);
  void run(async () => { status.value = await api('security/status'); emailProof.value = !status.value!.has_password; await loadExports(); });
});
onUnmounted(() => { if (timer) clearInterval(timer); clearProof(); emit('busy', false); });
</script>
<style scoped>
.account-data, form, .atlas-label { display: grid; gap: 12px; } .actions { display: flex; flex-wrap: wrap; gap: 8px; }
.code-field { display: flex; align-items: center; gap: 8px; min-width: 0; height: 40px; padding: 0 4px 0 14px; border-radius: 999px; background: var(--atlas-bg-muted); }
.code-field .atlas-input { flex: 1; min-width: 0; height: 32px; padding: 0; border: 0; background: transparent; box-shadow: none; }
.send-code { flex: none; margin: 0; padding: 0 10px 0 8px; border: 0; background: transparent; color: var(--atlas-fg); font: inherit; font-size: 13px; font-weight: 600; line-height: 1; white-space: nowrap; cursor: pointer; }
.send-code:hover:not(:disabled) { text-decoration: underline; }
.send-code:disabled { color: var(--atlas-fg-muted); font-weight: 500; text-decoration: none; cursor: default; }
.exports { padding: 0; list-style: none; } .exports li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--line); }
.deletion-preview { padding: 16px; border: 1px solid var(--line); border-radius: 12px; } .ack { display: flex; align-items: start; gap: 8px; } [role="alert"], .danger { color: var(--err); }
</style>
