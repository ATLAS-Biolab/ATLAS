<template>
  <BaseDialog :open="true" :dismissible="!busy" :title="t(retire ? 'admin.accounts.retireTitle' : 'admin.accounts.confirmChange')" @close="$emit('close')">
    <p>{{ displayName }} · {{ summary }}</p>
    <p v-if="retire" class="hint">{{ t('admin.accounts.retireHint') }}</p>
    <form @submit.prevent="submit">
      <label class="atlas-label">{{ t('admin.accounts.reason') }}
        <textarea v-model="reason" class="atlas-input" maxlength="500" required :disabled="busy" />
      </label>
      <label v-if="retire" class="atlas-label">{{ t('admin.accounts.retireName', { username: displayName }) }}
        <input v-model="confirmation" class="atlas-input" autocomplete="off" required :disabled="busy" />
      </label>
      <p v-if="error" role="alert">{{ error }}</p>
      <button class="atlas-btn" :class="retire ? 'atlas-btn-danger' : 'atlas-btn-primary'" :disabled="busy || !canSubmit">{{ t(retire ? 'admin.accounts.confirmRetire' : 'common.confirm') }}</button>
    </form>
  </BaseDialog>
</template>
<script setup lang="ts">
import { computed, ref } from 'vue';
import BaseDialog from './BaseDialog.vue';
import { apiFetch } from "@/api/client";
import { formatApiError } from '@/composables/useAuth';
import type { AdminUser, AdminUserChanges } from '@/lib/adminUsers';
import { adminUserName } from '@/lib/adminUserDisplay';
import { t } from '@/i18n';
const props = defineProps<{ user: AdminUser; changes: AdminUserChanges; retire?: boolean }>();
const emit = defineEmits<{ close: []; saved: [] }>();
const reason = ref(''), confirmation = ref(''), busy = ref(false), error = ref('');
const displayName = computed(() => adminUserName(props.user, props.user.username));
const summary = computed(() => {
  if (props.retire) return t('admin.accounts.retire');
  if (props.changes.role) return `${t('admin.users.colRole')}: ${t(props.changes.role === 'user' ? 'admin.users.roleUser' : 'admin.users.roleAdmin')}`;
  if (props.changes.is_active !== undefined) return t(props.changes.is_active ? 'common.enable' : 'common.disable');
  return t(props.changes.is_banned ? 'admin.users.ban' : 'admin.users.unban');
});
const canSubmit = computed(() => Boolean(reason.value.trim()) && (!props.retire || confirmation.value === displayName.value));
async function submit() {
  if (busy.value || !canSubmit.value) return;
  busy.value = true; error.value = '';
  try {
    const path = props.retire ? `/api/auth/admin/users/${encodeURIComponent(props.user.id)}/retirement` : `/api/auth/admin/users/${encodeURIComponent(props.user.id)}`;
    const payload = props.retire
      ? { reason: reason.value.trim(), expected_updated_at: props.user.updated_at }
      : { ...props.changes, reason: reason.value.trim(), expected_updated_at: props.user.updated_at };
    const res = await apiFetch(path, {
      method: props.retire ? 'POST' : 'PATCH',
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(formatApiError(data.detail, t('common.error.save')));
    emit('saved');
  } catch (e) { error.value = e instanceof Error ? e.message : t('common.error.save'); }
  finally { busy.value = false; }
}
</script>
<style scoped>
form, .atlas-label { display: grid; gap: 8px; } form { gap: 16px; } textarea { min-height: 80px; }
.hint { margin: 0; color: var(--muted); font-size: .82rem; line-height: 1.6; }
[role="alert"] { color: var(--err); }
</style>
