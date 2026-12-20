<template>
  <div class="account-access" :class="{ 'account-access--register': mode === 'register' }">
    <p v-if="!config && !configError" role="status" class="forgot-notice">{{ t('common.loading') }}</p>
    <p v-if="configError" role="alert" class="error">{{ configError }}</p>
    <AtlasPillSwitch
      v-if="mode === 'login' && config?.email_configured"
      class="atlas-pill-switch--fill access-methods"
      :count="2"
      :index="method === 'password' ? 0 : 1"
      :label="t('portal.login.methodLabel')"
    >
      <button :id="fieldId + '-password-tab'" ref="passwordTab" type="button" role="tab" :aria-selected="method === 'password'" :aria-controls="fieldId + '-panel'" :tabindex="method === 'password' ? 0 : -1" :class="{ active: method === 'password' }" :disabled="busy"
        @click="method = 'password'" @keydown.right.prevent="focusMethod('code')" @keydown.left.prevent="focusMethod('code')" @keydown.home.prevent="focusMethod('password')" @keydown.end.prevent="focusMethod('code')">{{ t('portal.login.passwordLogin') }}</button>
      <button :id="fieldId + '-code-tab'" ref="codeTab" type="button" role="tab" :aria-selected="method === 'code'" :aria-controls="fieldId + '-panel'" :tabindex="method === 'code' ? 0 : -1" :class="{ active: method === 'code' }" :disabled="busy"
        @click="method = 'code'" @keydown.right.prevent="focusMethod('password')" @keydown.left.prevent="focusMethod('password')" @keydown.home.prevent="focusMethod('password')" @keydown.end.prevent="focusMethod('code')">{{ t('portal.login.emailCodeLogin') }}</button>
    </AtlasPillSwitch>
    <form v-if="config" :id="fieldId + '-panel'" class="access-form" :role="mode === 'login' && config.email_configured ? 'tabpanel' : undefined" :aria-labelledby="mode === 'login' && config.email_configured ? fieldId + '-' + method + '-tab' : undefined" @submit.prevent="submit">
      <p v-if="mode === 'register' && config.registration_mode === 'closed'" class="forgot-notice">{{ t('portal.login.registrationClosed') }}</p>
      <template v-else>
        <div class="field">
          <label class="field-label" :for="fieldId + '-identifier'">{{ mode === 'login' && method === 'password' ? t('portal.login.identifier') : t('portal.login.email') }}</label>
          <div class="field-input-wrap">
            <AtlasIcon :name="mode === 'login' && method === 'password' ? 'i-user' : 'i-mail'" class="field-icon" />
            <input :id="fieldId + '-identifier'" v-model="identifier" class="field-input" :type="mode === 'login' && method === 'password' ? 'text' : 'email'" :placeholder="mode === 'login' && method === 'password' ? t('portal.login.identifier') : 'name@example.com'" maxlength="254" autocomplete="username" :disabled="busy" required />
          </div>
        </div>
        <template v-if="mode === 'register'">
          <div v-if="config.registration_mode === 'invite_only' || inviteCode" class="field">
            <label class="field-label" :for="fieldId + '-invite'">{{ t('portal.login.inviteCode') }}</label>
            <div class="field-input-wrap"><AtlasIcon name="i-shield" class="field-icon" /><input :id="fieldId + '-invite'" v-model="inviteCode" class="field-input" :placeholder="t('portal.login.inviteCode')" maxlength="128" :disabled="busy" required autocomplete="off" /></div>
          </div>
          <div class="field">
            <label class="field-label" :for="fieldId + '-nickname'">{{ t('portal.login.nickname') }}</label>
            <div class="field-input-wrap"><AtlasIcon name="i-user" class="field-icon" /><input :id="fieldId + '-nickname'" v-model="nickname" class="field-input" :placeholder="t('portal.login.nicknamePlaceholder')" maxlength="32" autocomplete="nickname" :disabled="busy" required /></div>
          </div>
          <div class="field">
            <label class="field-label" :for="fieldId + '-organization'">{{ t('portal.settings.profile.organization') }}</label>
            <div class="field-input-wrap"><AtlasIcon name="i-users" class="field-icon" /><input :id="fieldId + '-organization'" v-model="organization" class="field-input" maxlength="200" autocomplete="organization" :placeholder="t('portal.settings.profile.organizationPlaceholder')" :disabled="busy" /></div>
          </div>
        </template>
        <div v-if="needsCode" class="field">
          <label class="field-label" :for="fieldId + '-code'">{{ t('portal.login.code') }}</label>
          <div class="field-input-wrap">
            <AtlasIcon name="i-shield" class="field-icon" />
            <input :id="fieldId + '-code'" v-model="code" class="field-input code-input" :placeholder="t('portal.login.codePlaceholder')" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" :disabled="busy" required @input="code = code.replace(/\D/g, '')" />
            <button type="button" class="send-code" :disabled="busy || cooldown > 0 || !identifier || (mode === 'register' && config.registration_mode === 'invite_only' && !inviteCode)" @click="sendCode">{{ cooldown > 0 ? t('portal.login.resendIn', { seconds: cooldown }) : t('portal.login.sendCode') }}</button>
          </div>
        </div>
        <template v-if="needsPassword">
          <div class="field">
            <label class="field-label" :for="fieldId + '-password'">{{ mode === 'forgot' ? t('portal.login.newPassword') : t('portal.login.password') }}</label>
            <div class="field-input-wrap">
              <AtlasIcon name="i-lock" class="field-icon" />
              <input :id="fieldId + '-password'" v-model="password" class="field-input" :type="showPassword ? 'text' : 'password'" :placeholder="t(mode === 'login' ? 'portal.login.passwordPlaceholderLogin' : 'portal.login.passwordPlaceholderRegister')" maxlength="128" :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" :disabled="busy" required />
              <button type="button" class="toggle-pwd" :aria-label="t(showPassword ? 'portal.login.hidePassword' : 'portal.login.showPassword')" @click="showPassword = !showPassword"><AtlasIcon name="i-eye" /></button>
            </div>
          </div>
          <div v-if="mode !== 'login'" class="field">
            <label class="field-label" :for="fieldId + '-confirm'">{{ t('portal.login.passwordConfirm') }}</label>
            <div class="field-input-wrap">
              <AtlasIcon name="i-lock" class="field-icon" />
              <input :id="fieldId + '-confirm'" v-model="passwordConfirm" class="field-input" :type="showPasswordConfirm ? 'text' : 'password'" :placeholder="t('portal.login.passwordConfirmPlaceholder')" maxlength="128" autocomplete="new-password" :disabled="busy" required />
              <button type="button" class="toggle-pwd" :aria-label="t(showPasswordConfirm ? 'portal.login.hidePassword' : 'portal.login.showPassword')" @click="showPasswordConfirm = !showPasswordConfirm"><AtlasIcon name="i-eye" /></button>
            </div>
          </div>
        </template>
        <button class="login-btn" type="submit" :disabled="busy || (needsCode && !challenge && !forgotSent) || (mode === 'forgot' && !config.email_configured)">{{ busy ? t('common.loading') : mode === 'register' ? t('portal.login.submitRegister') : mode === 'forgot' ? t('portal.login.resetSubmit') : t('portal.login.submitLogin') }}</button>
      </template>
      <p v-if="notice" role="status" class="notice">{{ notice }}</p>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <div v-if="mode === 'login'" class="access-links">
        <p v-if="config.registration_mode !== 'closed'" class="register-hint">{{ t('portal.login.noAccount') }} <button type="button" class="register-link" :disabled="busy" @click="emit('update:mode', 'register')">{{ t('portal.login.registerNow') }}</button></p>
        <button v-if="method === 'password' && config.email_configured" type="button" class="forgot-link" :disabled="busy" @click="emit('update:mode', 'forgot')">{{ t('portal.login.forgot') }}</button>
      </div>
      <p v-else class="register-hint">
        <span v-if="mode === 'register'">{{ t('portal.login.hasAccount') }} </span><button type="button" class="register-link" :disabled="busy" @click="emit('update:mode', 'login')">{{ t('portal.login.backToLogin') }}</button>
      </p>
    </form>
  </div>
</template>
<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, useId, watch } from 'vue';
import { fetchPublicConfig, useAuth, type PublicConfig } from '@/composables/useAuth';
import { t } from '@/i18n';
import AtlasIcon from '@/components/common/AtlasIcon.vue';
import AtlasPillSwitch from '@/components/common/AtlasPillSwitch.vue';
type Mode = 'login' | 'register' | 'forgot';
const props = defineProps<{ mode: Mode; invite?: string }>();
const emit = defineEmits<{ 'update:mode': [Mode]; authenticated: [any] }>();
const { login, register, requestEmailCode, verifyEmailCode, forgotPassword, forgotPasswordConfirm } = useAuth();
const config = ref<PublicConfig | null>(null);
const configError = ref('');
const method = ref<'code' | 'password'>('password');
const fieldId = useId();
const codeTab = ref<HTMLButtonElement | null>(null);
const passwordTab = ref<HTMLButtonElement | null>(null);
const showPassword = ref(false);
const showPasswordConfirm = ref(false);
function focusMethod(value: 'code' | 'password') {
  method.value = value;
  void nextTick(() => (value === 'code' ? codeTab.value : passwordTab.value)?.focus());
}

const identifier = ref('');
const nickname = ref('');
const organization = ref('');
const inviteCode = ref(props.invite || '');
watch(() => props.invite, (value) => { if (value) inviteCode.value = value; });
const password = ref('');
const passwordConfirm = ref('');
const code = ref('');
const challenge = ref('');
const signupTicket = ref('');
const forgotSent = ref(false);
const busy = ref(false);
const notice = ref('');
const error = ref('');
const cooldown = ref(0);
let deadline = 0;
let timer: ReturnType<typeof setInterval> | undefined;
const needsCode = computed(() => Boolean(config.value?.email_configured) && (props.mode !== 'login' || method.value === 'code'));
const needsPassword = computed(() => (props.mode === 'login' && method.value === 'password') || (props.mode === 'register' && !config.value?.email_configured) || props.mode === 'forgot');
onMounted(async () => {
  config.value = await fetchPublicConfig();
  if (!config.value) configError.value = t('portal.login.configUnavailable');
  else if (!config.value.email_configured) method.value = 'password';
  timer = setInterval(() => { cooldown.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000)); }, 250);
});
onUnmounted(() => { if (timer) clearInterval(timer); });
watch(() => [props.mode, method.value, identifier.value, inviteCode.value], () => {
  password.value = ''; passwordConfirm.value = ''; showPassword.value = false; showPasswordConfirm.value = false;
  challenge.value = ''; signupTicket.value = ''; code.value = ''; forgotSent.value = false; error.value = ''; notice.value = '';
});
async function sendCode() {
  busy.value = true; error.value = ''; notice.value = '';
  try {
    if (props.mode === 'forgot') {
      await forgotPassword(identifier.value.trim()); forgotSent.value = true; deadline = Date.now() + 60000;
    } else {
      const result = await requestEmailCode({ email: identifier.value.trim(), purpose: props.mode === 'register' ? 'signup' : 'login', invite_code: inviteCode.value || undefined });
      challenge.value = result.challenge_id; deadline = Date.now() + result.retry_after * 1000;
    }
    cooldown.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    notice.value = props.mode === 'register' ? t('portal.login.codeSent') : t('portal.login.codeSentHint');
  } catch (e) { error.value = e instanceof Error ? e.message : t('portal.login.errorSendCode'); }
  finally { busy.value = false; }
}
function assignedUsername(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(4));
  return `u${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
}
async function submit() {
  busy.value = true; error.value = '';
  try {
    if (needsPassword.value && props.mode !== 'login' && password.value !== passwordConfirm.value) throw new Error(t('portal.login.errorPasswordMismatch'));
    if (props.mode === 'forgot') {
      await forgotPasswordConfirm({ email: identifier.value.trim(), code: code.value, new_password: password.value, password_confirm: passwordConfirm.value });
      emit('update:mode', 'login'); password.value = ''; passwordConfirm.value = ''; notice.value = t('portal.login.resetSuccess'); return;
    }
    let result;
    if (props.mode === 'register' && config.value?.email_configured) {
      if (!signupTicket.value) {
        const verified = await verifyEmailCode(challenge.value, code.value);
        signupTicket.value = verified.signup_ticket;
      }
      result = await register({ signup_ticket: signupTicket.value, nickname: nickname.value.trim(), organization: organization.value });
    } else if (props.mode === 'register') {
      const assigned = assignedUsername();
      await register({ username: assigned, email: identifier.value, password: password.value, password_confirm: passwordConfirm.value, nickname: nickname.value.trim(), organization: organization.value, invite_code: inviteCode.value || undefined });
      result = await login(identifier.value, password.value);
    } else if (method.value === 'code') result = await verifyEmailCode(challenge.value, code.value);
    else result = await login(identifier.value, password.value);
    emit('authenticated', result);
  } catch (e) { error.value = e instanceof Error ? e.message : t('portal.login.errorLogin'); }
  finally { busy.value = false; }
}
</script>
<style scoped>

.access-form {
  display: grid;
  gap: 18px;
}

.field {
  display: grid;
  gap: 8px;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--login-label);
}

.field-input-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.field-icon {
  position: absolute;
  left: 16px;
  width: 16px;
  height: 16px;
  color: var(--login-icon);
  pointer-events: none;
}

.field-input {
  width: 100%;
  padding: 12px 44px 12px 42px;
  border: 1px solid var(--login-line);
  border-radius: 999px;
  background: var(--login-input);
  color: var(--login-label);
  caret-color: var(--login-label);
  font-size: 14px;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.field-input::placeholder {
  color: var(--login-placeholder);
}

.field-input:focus,
.field-input:focus-visible {
  outline: none;
  box-shadow: none;
  border-color: var(--login-focus-border);
  background: var(--login-focus-bg);
}

.field-input[type="password"]::-ms-reveal,
.field-input[type="password"]::-ms-clear {
  display: none;
}

.field-input::-webkit-credentials-auto-fill-button {
  visibility: hidden;
  display: none !important;
  pointer-events: none;
  position: absolute;
  right: 0;
}

.field-input:-webkit-autofill,
.field-input:-webkit-autofill:hover,
.field-input:-webkit-autofill:focus {
  -webkit-text-fill-color: var(--login-label);
  caret-color: var(--login-label);
  box-shadow: 0 0 0 1000px var(--login-autofill) inset;
  transition: background-color 9999s ease-out;
}

.toggle-pwd {
  position: absolute;
  right: 10px;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--login-toggle);
  cursor: pointer;
}

.toggle-pwd:hover {
  color: var(--login-ink);
}

.access-links {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.access-links .register-hint {
  text-align: left;
}

.access-links .forgot-link {
  margin-left: auto;
  flex: none;
}

.forgot-link {
  font-size: 13px;
  color: var(--login-forgot);
  text-decoration: none;
}

.forgot-link:hover {
  color: var(--login-ink);
}

.forgot-notice {
  margin: -12px 0 16px;
  padding: 10px 14px;
  border: 1px solid var(--login-line);
  border-radius: 12px;
  background: var(--login-input);
  color: var(--login-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.resend-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.resend-hint {
  font-size: 12px;
  line-height: 1.5;
  color: var(--login-muted);
}

.resend-btn {
  flex: none;
  border: none;
  background: transparent;
  padding: 0;
  color: var(--login-link);
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
}

.resend-btn:hover:not(:disabled) {
  text-decoration: underline;
}

.resend-btn:disabled {
  color: var(--login-forgot);
  cursor: not-allowed;
}

.field-input[readonly] {
  opacity: 0.7;
}

.login-btn {
  appearance: none;
  width: 100%;
  padding: 12px;
  border: none;
  border-radius: 999px;
  background: var(--login-cta-bg);
  color: var(--login-cta-fg);
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease, opacity 0.15s ease;
}

.login-btn:hover:not(:disabled) {
  background: var(--login-cta-hover);
}

.login-btn:disabled {
  background: var(--login-cta-disabled-bg);
  color: var(--login-cta-disabled-fg);
  cursor: not-allowed;
}

.register-hint {
  margin: 0;
  text-align: center;
  font-size: 13px;
  color: var(--login-muted);
}

.register-link {
  border: none;
  background: transparent;
  padding: 0;
  color: var(--login-link);
  font-size: 13px;
  cursor: pointer;
}

.register-link:hover:not(:disabled) {
  text-decoration: underline;
}

.register-link:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.error {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: #e07068;
  text-align: center;
}

.notice {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: #3da56a;
  text-align: center;
}


.account-access--register .access-form {
  gap: 12px;
}

.account-access--register .field {
  gap: 5px;
}

.account-access--register .field-input {
  padding-top: 10px;
  padding-bottom: 10px;
}

.account-access { display: grid; gap: 18px; }
.access-methods > button { flex: 1 1 0; }
.code-input { padding-right: 136px; }
.send-code { position: absolute; right: 16px; border: 0; background: transparent; color: var(--login-link); font: inherit; font-size: 12px; padding: 6px 0 6px 12px; cursor: pointer; white-space: nowrap; }
.send-code:hover:not(:disabled) { text-decoration: underline; }
.send-code:disabled { color: var(--login-forgot); cursor: not-allowed; }
.forgot-link { border: 0; padding: 0; background: transparent; cursor: pointer; }
.field-input:disabled { opacity: .65; }
.access-methods > button:focus-visible, .send-code:focus-visible, .toggle-pwd:focus-visible, .register-link:focus-visible, .forgot-link:focus-visible { outline: 2px solid var(--login-focus-border); outline-offset: 3px; }
</style>
