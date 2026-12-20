import { createApp, h, nextTick } from 'vue';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AdminUserChangeDialog from './AdminUserChangeDialog.vue';
import AdminUserDetailDialog from './AdminUserDetailDialog.vue';
import type { AdminUser } from '@/lib/adminUsers';
import { __resetLocaleForTests, setLocalePreference } from '@/i18n';
const mocks = vi.hoisted(() => ({ api: vi.fn() }));
vi.mock('@/composables/useAccountAccess', () => ({ accountAccessRequest: mocks.api }));
vi.mock('@/composables/useAuth', () => ({ authHeaders: () => ({}), formatApiError: (d: any, f: string) => d?.message || f }));
const fetchMock = vi.fn(), saved = vi.fn();
let app: ReturnType<typeof createApp> | null, root: HTMLElement;
const user: AdminUser = { id: 'user_123', username: 'u914f8c5c5a', nickname: 'Worker', email: 'worker@example.test', organization: 'Test Lab', email_verified: false, role: 'user', is_active: true, is_banned: false, has_password: true, created_at: '2026-10-23T01:00:00+00:00', updated_at: '2026-10-23T01:00:00+00:00' };
async function flush() { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick(); } }
async function mount(component: any, props: Record<string, unknown>) { root = document.createElement('div'); document.body.append(root); app = createApp({ render: () => h(component, props) }); app.mount(root); await flush(); }
function fill(selector: string, value: string) { const input = root.querySelector<HTMLInputElement>(selector)!; input.value = value; input.dispatchEvent(new Event('input', { bubbles: true })); }
async function submit() { root.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })); await flush(); }
beforeEach(() => {
  __resetLocaleForTests(); setLocalePreference('zh-CN'); localStorage.clear(); saved.mockReset(); mocks.api.mockReset(); fetchMock.mockReset(); vi.stubGlobal('fetch', fetchMock);
  mocks.api.mockImplementation(async (path: string) => path === 'security/status' ? { has_password: true, mfa_enabled: true, email_verified: true } : { reauth_token: 'proof-once' });
  fetchMock.mockResolvedValue({ ok: true, json: async () => ({ user }) });
});
afterEach(() => { app?.unmount(); app = null; root?.remove(); vi.unstubAllGlobals(); });
it('confirms an administrative change using only the reason and current account version', async () => {
  await mount(AdminUserChangeDialog, { user, changes: { is_banned: true }, onSaved: saved });
  fill('textarea', '审核通过'); await submit();
  expect(mocks.api).not.toHaveBeenCalled();
  expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ is_banned: true, reason: '审核通过', expected_updated_at: user.updated_at });
  expect(saved).toHaveBeenCalledOnce(); expect(root.querySelector('input[type=password]')).toBeNull();
});
it('requires the display name before an administrator retires an account', async () => {
  await mount(AdminUserChangeDialog, { user, changes: {}, retire: true, onSaved: saved });
  expect(root.textContent).toContain('Worker');
  expect(root.textContent).not.toContain('u914f8c5c5a');
  fill('textarea', '违规清理'); await submit();
  expect(fetchMock).not.toHaveBeenCalled();
  fill('input[autocomplete=off]', 'Worker'); await submit();
  expect(fetchMock.mock.calls[0][0]).toBe('/api/auth/admin/users/user_123/retirement');
  expect(fetchMock.mock.calls[0][1].method).toBe('POST');
  expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ reason: '违规清理', expected_updated_at: user.updated_at });
  expect(saved).toHaveBeenCalledOnce();
});
it('shows version conflicts without confirming a change', async () => {
  fetchMock.mockResolvedValue({ ok: false, json: async () => ({ detail: { message: 'Refresh account details' } }) });
  await mount(AdminUserChangeDialog, { user, changes: { is_active: false }, onSaved: saved });
  fill('textarea', 'Reviewed account deactivation'); await submit();
  expect(saved).not.toHaveBeenCalled(); expect(root.querySelector('[role=alert]')!.textContent).toContain('Refresh account details');
});
it('shows account details and filters activity safely', async () => {
  fetchMock.mockImplementation(async (path: string) => ({ ok: true, json: async () => path.includes('/events?') ? { items: [{ id: 'event1', action: 'account.banned', outcome: 'success', actor_id: 'admin1', actor_username: 'u1234567890', actor_nickname: 'Boss', reason: '<script>never-execute</script>', created_at: user.created_at }, { id: 'event2', action: 'account.role_changed.user_to_platform_admin', outcome: 'success', reason: '', created_at: user.created_at }], total: 2 } : { user, last_login: { created_at: user.created_at } } }));
  await mount(AdminUserDetailDialog, { userId: user.id }); expect(root.textContent).not.toContain('两步验证'); expect(root.textContent).toContain('Worker'); expect(root.textContent).not.toContain('u914f8c5c5a'); expect(root.textContent).toContain('Boss'); expect(root.textContent).not.toContain('u1234567890'); expect(root.querySelector('.actor')?.getAttribute('title')).toBeNull(); expect(root.textContent).toContain('封禁账号'); expect(root.textContent).toContain('角色变更：普通用户 → 实例管理员'); expect(root.textContent).toContain('Test Lab');
  expect(root.textContent).toContain('<script>never-execute</script>'); expect(root.querySelector('script')).toBeNull();
  root.querySelector<HTMLButtonElement>('[data-detail-filter="action"] .atlas-select-trigger')!.click(); await flush();
  [...document.body.querySelectorAll<HTMLButtonElement>('.atlas-select-option')].find((opt) => opt.textContent?.includes('封禁账号'))!.click(); await flush();
  expect(fetchMock.mock.calls.at(-1)![0]).toContain('action=account.banned');
});

it('renders legacy/unknown user roles via roleLabel instead of admin', async () => {
  const legacyUser: AdminUser = { ...user, role: 'developer' };
  fetchMock.mockImplementation(async (path: string) => ({ ok: true, json: async () => path.includes('/events?') ? { items: [], total: 0 } : { user: legacyUser, last_login: null } }));
  await mount(AdminUserDetailDialog, { userId: legacyUser.id });
  expect(root.textContent).not.toContain('实例管理员');
});
