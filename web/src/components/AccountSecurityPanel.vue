<template>
  <div v-if="!dialogOnly" class="security-panel">
    <div class="security-heading">
      <h4>{{ t('portal.settings.tabs.change-password') }}</h4>
    </div>
    <p v-if="!status">{{ t('common.loading') }}</p>
    <div v-else class="account-list">
      <div class="account-row">
        <div class="account-copy">
          <div class="account-title">{{ t('portal.settings.profile.email') }}</div>
          <p class="account-hint">{{ t('portal.settings.profile.emailHint') }}</p>
        </div>
        <div class="account-control">
          <span v-if="status.email" class="account-value">{{ status.email }}</span>
          <button type="button" class="atlas-btn atlas-btn-ghost row-action" :disabled="busy" @click="openEditor('email_change')">
            {{ t(status.email ? 'portal.settings.profile.changeEmail' : 'portal.security.bindEmail') }}
          </button>
        </div>
      </div>
      <div class="account-row">
        <div class="account-copy">
          <div class="account-title">{{ t('portal.security.password') }}</div>
          <p class="account-hint">{{ t('portal.settings.profile.passwordHint') }}</p>
        </div>
        <button type="button" class="atlas-btn atlas-btn-ghost row-action" :disabled="busy" @click="openEditor('password_set')">
          {{ t(status.has_password ? 'portal.security.changePassword' : 'portal.security.setPassword') }}
        </button>
      </div>
    </div>
  </div>
  <div v-if="editing" class="security-pop" role="dialog" aria-modal="false" :aria-label="dialogTitle">
    <form v-if="status" class="security-sheet security-form" @submit.prevent="submit">
      <header class="security-sheet-head">
        <h3>{{ dialogTitle }}</h3>
        <button type="button" class="security-sheet-close" :aria-label="t('common.close')" @click="closeEditor">×</button>
        <p>{{ dialogLead }}</p>
      </header>
      <label v-if="action === 'email_change'" class="atlas-label">{{ t('portal.security.newEmail') }}
        <input v-model="target" class="atlas-input" type="email" maxlength="254" :disabled="busy || !!grant" required />
      </label>
      <template v-if="action === 'password_set'">
        <label class="atlas-label">{{ t('portal.settings.changePassword.next') }}
          <input v-model="nextPassword" class="atlas-input" type="password" autocomplete="new-password" maxlength="128" :disabled="busy" required />
        </label>
        <label class="atlas-label">{{ t('portal.settings.changePassword.confirm') }}
          <input v-model="confirmPassword" class="atlas-input" type="password" autocomplete="new-password" maxlength="128" :disabled="busy" required />
        </label>
      </template>
      <template v-if="!grant">
        <div v-if="status.has_password && status.email_verified" class="security-actions">
          <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" :aria-pressed="proof === 'password'" @click="proof = 'password'">{{ t('portal.login.passwordLogin') }}</button>
          <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" :aria-pressed="proof === 'email'" @click="proof = 'email'">{{ t('portal.security.emailVerification') }}</button>
        </div>
        <label v-if="proof === 'password'" class="atlas-label">{{ t('portal.settings.changePassword.current') }}
          <input v-model="password" class="atlas-input" type="password" autocomplete="current-password" maxlength="128" :disabled="busy" required />
        </label>
        <template v-else>
          <label class="atlas-label">{{ t('portal.login.code') }}
            <span class="code-field">
              <input v-model="emailCode" class="atlas-input" autocomplete="one-time-code" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" :disabled="busy" required />
              <button type="button" class="send-code" :disabled="busy || cooldown > 0 || !status.email_verified || (action === 'email_change' && !target)" @click="requestProofCode">
                {{ cooldown > 0 ? t('portal.login.resendIn', { seconds: cooldown }) : t('portal.login.sendCode') }}
              </button>
            </span>
          </label>
        </template>
      </template>
      <template v-else-if="action === 'email_change'">
        <label class="atlas-label">{{ t('portal.security.newEmailCode') }}
          <span class="code-field">
            <input v-model="newEmailCode" class="atlas-input" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" :disabled="busy" required />
            <button type="button" class="send-code" :disabled="busy || cooldown > 0" @click="requestNewEmailCode">{{ cooldown > 0 ? t('portal.login.resendIn', { seconds: cooldown }) : t('portal.login.sendCode') }}</button>
          </span>
        </label>
      </template>
      <p v-if="notice" role="status" class="code-notice">{{ notice }}</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <div class="security-submit">
        <button type="button" class="atlas-btn atlas-btn-ghost" :disabled="busy" @click="closeEditor">{{ t('common.cancel') }}</button>
        <button type="submit" class="atlas-btn atlas-btn-primary" :disabled="busy || (!!grant && action === 'email_change' && !newChallenge)">
          {{ t(grant ? `portal.security.actions.${action}` : action === 'password_set' ? 'portal.security.actions.password_set' : 'portal.security.verify') }}
        </button>
      </div>
    </form>
    <p v-else class="security-sheet">{{ t('common.loading') }}</p>
  </div>
</template>
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { apiFetch } from "@/api/client";
import { formatApiError } from '@/composables/useAuth';
import { useAuthStore } from '@/stores/auth';
import { t } from '@/i18n';
type Action = 'password_set' | 'email_change';
interface Status { email: string | null; has_password: boolean; email_verified: boolean }
const props = defineProps<{ initialAction?: Action | null; dialogOnly?: boolean }>();
const emit = defineEmits<{ changed: []; close: [] }>();
const router = useRouter();
const auth = useAuthStore();
const status = ref<Status | null>(null);
const action = ref<Action>(props.initialAction || 'password_set');
const editing = ref(Boolean(props.initialAction));
const target = ref('');
const proof = ref<'password' | 'email'>('password');
const password = ref('');
const emailCode = ref('');
const grant = ref('');
const challenge = ref('');
const nextPassword = ref('');
const confirmPassword = ref('');
const newChallenge = ref('');
const newEmailCode = ref('');
const busy = ref(false);
const error = ref('');
const notice = ref('');
const cooldown = ref(0);
let deadline = 0;
let timer: ReturnType<typeof setInterval> | undefined;
function reset() {
  grant.value = ''; challenge.value = ''; password.value = ''; emailCode.value = ''; nextPassword.value = ''; confirmPassword.value = ''; newChallenge.value = ''; newEmailCode.value = ''; error.value = ''; notice.value = ''; deadline = 0; cooldown.value = 0;
}
const dialogTitle = computed(() => {
  if (action.value === 'email_change') return t(status.value?.email ? 'portal.settings.profile.changeEmail' : 'portal.security.bindEmail');
  return t(status.value?.has_password ? 'portal.security.changePassword' : 'portal.security.setPassword');
});
const dialogLead = computed(() => t(action.value === 'email_change' ? 'portal.security.emailDialogLead' : 'portal.security.passwordDialogLead'));
function closeEditor() {
  editing.value = false;
  reset();
  emit('close');
}
function openEditor(next: Action) {
  if (editing.value && action.value === next) { closeEditor(); return; }
  action.value = next;
  editing.value = true;
}
watch(() => props.initialAction, (value) => {
  if (!value) return;
  action.value = value;
  editing.value = true;
});
watch([action, target, proof], reset);
async function api(path: string, body?: Record<string, unknown>) {
  const res = await apiFetch('/api/auth/security/' + path, { method: body ? 'POST' : 'GET', ...(body ? { body: JSON.stringify(body) } : {}) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(formatApiError(data.detail, t('common.error.save')));
  return data;
}
async function run(task: () => Promise<void>) {
  busy.value = true; error.value = ''; notice.value = '';
  try { await task(); } catch (e) { error.value = e instanceof Error ? e.message : t('common.error.save'); }
  finally { busy.value = false; }
}
function startCooldown(seconds: number) { deadline = Date.now() + seconds * 1000; cooldown.value = seconds; }
function requestProofCode() { return run(async () => {
  const result = await api('reauth-code', { purpose: action.value, target: action.value === 'email_change' ? target.value : '' });
  challenge.value = result.challenge_id; startCooldown(result.retry_after); notice.value = t('portal.login.codeSentHint');
}); }
async function proveIdentity() {
  const result = await api('reauthenticate', { purpose: action.value, target: action.value === 'email_change' ? target.value : '', ...(proof.value === 'password' ? { password: password.value } : { challenge_id: challenge.value, code: emailCode.value }) });
  grant.value = result.reauth_token; password.value = ''; emailCode.value = ''; deadline = 0; cooldown.value = 0;
}
function submit() { return run(async () => {
  if (action.value === 'password_set' && nextPassword.value !== confirmPassword.value) throw new Error(t('common.error.auth.password_confirm_mismatch'));
  if (!grant.value) {
    await proveIdentity();
    if (action.value === 'email_change') return;
  }
  await complete();
}); }
function requestNewEmailCode() { return run(async () => {
  const result = await api('email-code', { reauth_token: grant.value, email: target.value });
  newChallenge.value = result.challenge_id; startCooldown(result.retry_after); notice.value = t('portal.login.codeSentHint');
}); }
async function complete() {
  if (action.value === 'password_set') {
    if (nextPassword.value !== confirmPassword.value) throw new Error(t('common.error.auth.password_confirm_mismatch'));
    await api('password', { reauth_token: grant.value, new_password: nextPassword.value, password_confirm: confirmPassword.value });
  } else if (action.value === 'email_change') await api('email', { reauth_token: grant.value, email: target.value, challenge_id: newChallenge.value, code: newEmailCode.value });
  reset(); auth.clear(); auth.clearRevokeNotice(); emit('changed');
  await router.replace('/login');
}
onMounted(() => {
  void run(async () => { status.value = await api('status'); proof.value = status.value?.has_password ? 'password' : 'email'; });
  timer = setInterval(() => { cooldown.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000)); }, 250);
});
onUnmounted(() => { if (timer) clearInterval(timer); });
</script>
<style scoped>
.security-panel { display: grid; gap: 0; min-width: 0; }
.security-pop {
  position: fixed;
  z-index: 230;
  top: 50%;
  left: 50%;
  width: min(520px, calc(100vw - 32px));
  transform: translate(-50%, -50%);
  pointer-events: none;
}
.security-sheet {
  pointer-events: auto;
  padding: 16px 18px 14px;
  border: none;
  border-radius: 16px;
  background: var(--atlas-surface);
  box-shadow: 0 16px 40px rgb(0 0 0 / 0.12);
}
.security-sheet-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 28px;
  align-items: center;
  column-gap: 8px;
  row-gap: 4px;
  margin: 0 0 16px;
  padding: 0;
  border: none;
}
.security-sheet-head h3 { margin: 0; font-size: 16px; font-weight: 650; line-height: 28px; color: var(--atlas-fg); }
.security-sheet-head p { grid-column: 1 / -1; margin: 0; font-size: 12px; line-height: 1.45; color: var(--atlas-fg-muted); }
.security-sheet-close { display: grid; place-items: center; width: 28px; height: 28px; padding: 0; border: 0; border-radius: 999px; background: transparent; color: var(--atlas-fg-muted); font-size: 18px; line-height: 1; cursor: pointer; }
.security-sheet-close:hover { background: var(--atlas-bg-muted); color: var(--atlas-fg); }
.security-form { display: grid; gap: 14px; margin: 0; }
.security-form .atlas-btn,
.row-action { border-radius: 999px; }
.security-form .atlas-input {
  width: 100%;
  height: 40px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: var(--atlas-bg-muted);
  box-shadow: none;
}
.security-form .atlas-input:focus,
.security-form .atlas-input:focus-visible {
  outline: none;
  background: color-mix(in srgb, var(--atlas-fg) 6%, var(--atlas-bg-muted));
  border-color: color-mix(in srgb, var(--atlas-fg) 18%, transparent);
  box-shadow: none;
}
.code-field { display: flex; align-items: center; gap: 8px; min-width: 0; height: 40px; padding: 0 4px 0 14px; border-radius: 999px; background: var(--atlas-bg-muted); }
.code-field .atlas-input { flex: 1; min-width: 0; height: 32px; padding: 0; border-color: transparent; background: transparent; box-shadow: none; }
.send-code { flex: none; margin: 0; padding: 0 12px 0 8px; border: 0; background: transparent; box-shadow: none; color: var(--atlas-fg); font: inherit; font-size: 13px; font-weight: 600; line-height: 1; white-space: nowrap; cursor: pointer; }
.send-code:hover:not(:disabled) { text-decoration: underline; }
.send-code:disabled { color: var(--atlas-fg-muted); font-weight: 500; text-decoration: none; cursor: default; }
.code-notice { margin: 0; font-size: 13px; font-weight: 600; line-height: 1.4; color: #3da56a; white-space: nowrap; }
.security-heading { margin: 0 0 4px; }
.security-heading h4 { margin: 0; color: var(--atlas-fg); font-size: 16px; font-weight: 650; }
.security-panel p { margin: 0; line-height: 1.5; }
.account-list { display: flex; flex-direction: column; }
.account-row { display: flex; align-items: center; justify-content: space-between; gap: 24px; min-height: 68px; padding: 14px 0; border-bottom: 1px solid var(--atlas-border); }
.account-copy { display: grid; gap: 2px; min-width: 0; }
.account-title { font-size: 14px; font-weight: 600; color: var(--atlas-fg); }
.account-hint { font-size: 12px; line-height: 1.4; color: var(--atlas-fg-muted); }
.account-control { display: flex; align-items: center; justify-content: flex-end; gap: 12px; min-width: 0; }
.account-value { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 14px; color: var(--atlas-fg-muted); }
.row-action { border-radius: 999px; padding-inline: 16px; }
.security-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.security-actions [aria-pressed="true"] { background: var(--atlas-accent-muted); border-color: var(--atlas-accent); color: var(--atlas-fg); }
.security-form > .atlas-btn { justify-self: start; }
.security-form > .atlas-btn-primary { justify-self: end; }
.security-submit { display: flex; justify-content: flex-end; gap: 8px; }
.atlas-label { display: grid; gap: 6px; margin: 0; min-width: 0; font-size: 13px; font-weight: 500; color: var(--atlas-fg); }
[role="alert"] { color: var(--atlas-danger); }
</style>
