import { createApp, h, nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AccountDataPanel from './AccountDataPanel.vue';
import { useAuthStore } from '@/stores/auth';
import { __resetLocaleForTests, setLocalePreference } from '@/i18n';
const mocks = vi.hoisted(() => ({ api: vi.fn(), replace: vi.fn() }));
vi.mock('@/composables/useAccountAccess', () => ({ accountAccessRequest: mocks.api }));
vi.mock('vue-router', () => ({ useRouter: () => ({ replace: mocks.replace }) }));
vi.mock('@/composables/useAuth', () => ({ authHeaders: () => ({}), formatApiError: (d: any, f: string) => d?.message || f }));
let app: ReturnType<typeof createApp> | null, root: HTMLElement;
const preview = { fingerprint: 'a'.repeat(64), username: 'alice', memberships: [], owned_projects: [], snapshots: [], shared_files: 0, published_contributions: 0, last_admin: false, active_work: 0, can_delete: true };
async function flush() { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick(); } }
async function mount() { root = document.createElement('div'); document.body.append(root); app = createApp({ render: () => h(AccountDataPanel) }); app.mount(root); await flush(); }
function button(text: string) { return [...root.querySelectorAll('button')].find(button => button.textContent?.includes(text))!; }
function fill(selector: string, value: string) { const field = root.querySelector<HTMLInputElement>(selector)!; field.value = value; field.dispatchEvent(new Event('input', { bubbles: true })); }
async function submit() { root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush(); }
beforeEach(() => {
  setActivePinia(createPinia()); __resetLocaleForTests(); setLocalePreference('zh-CN'); localStorage.clear(); useAuthStore().setSession('cookie', 'alice', 'csrf'); mocks.api.mockReset(); mocks.replace.mockReset();
  mocks.api.mockImplementation(async (path: string) => {
    if (path === 'security/status') return { has_password: true, email_verified: true };
    if (path === 'account/exports') return { items: [] };
    if (path === 'account/deletion-preview') return preview;
    if (path === 'security/reauthenticate') return { reauth_token: 'single-use-proof' };
    return { status: 'ok' };
  });
});
afterEach(() => { app?.unmount(); app = null; root?.remove(); vi.unstubAllGlobals(); });
it('generates an archive directly from the signed-in account', async () => {
  await mount(); button('生成数据导出包').click(); await flush();
  expect(mocks.api).toHaveBeenCalledWith('account/exports', {});
  expect(mocks.api.mock.calls.some(call => call[0] === 'security/reauthenticate')).toBe(false);
  expect(root.querySelector('input[type=password]')).toBeNull();
  expect(root.textContent).toContain('导出包已生成');
});
it('shows project ownership and last-administrator blockers without a deletion form', async () => {
  mocks.api.mockImplementation(async path => path === 'security/status' ? { has_password: true } : path === 'account/exports' ? { items: [] } : { ...preview, last_admin: true, owned_projects: [{ id: 'proj1', name: 'Team research' }], can_delete: false });
  await mount(); button('注销账号').click(); await flush();
  expect(root.textContent).toContain('Team research'); expect(root.querySelector('form')).toBeNull();
  expect(mocks.api).not.toHaveBeenCalledWith('account/deletion', expect.anything());
});
it('requires typed confirmation and acknowledgement and binds deletion to the preview', async () => {
  await mount(); button('注销账号').click(); await flush();
  expect(button('确认永久注销账号').disabled).toBe(true);
  fill('input[autocomplete=off]', 'alice');
  const checkbox = root.querySelector<HTMLInputElement>('input[type=checkbox]')!; checkbox.checked = true; checkbox.dispatchEvent(new Event('change', { bubbles: true })); await flush();
  fill('input[type=password]', 'secret123'); await submit();
  expect(mocks.api).toHaveBeenCalledWith('security/reauthenticate', expect.objectContaining({ purpose: 'account_delete', target: preview.fingerprint }));
  expect(mocks.api).toHaveBeenCalledWith('account/deletion', { reauth_token: 'single-use-proof', fingerprint: preview.fingerprint, confirmation: 'alice', acknowledge_irreversible: true });
  expect(useAuthStore().authSessionId).toBeNull(); expect(mocks.replace).toHaveBeenCalledWith('/login?account_deleted=1');
});
it('keeps the account signed in when the preview changes and deletion is refused', async () => {
  const original = mocks.api.getMockImplementation()!;
  mocks.api.mockImplementation(async (path, body) => { if (path === 'account/deletion') throw new Error('Refresh impact preview'); return original(path, body); });
  await mount(); button('注销账号').click(); await flush(); fill('input[autocomplete=off]', 'alice');
  const checkbox = root.querySelector<HTMLInputElement>('input[type=checkbox]')!; checkbox.checked = true; checkbox.dispatchEvent(new Event('change', { bubbles: true }));
  fill('input[type=password]', 'secret123'); await submit();
  expect(useAuthStore().authSessionId).toBe('cookie'); expect(mocks.replace).not.toHaveBeenCalled(); expect(root.textContent).toContain('Refresh impact preview');
});
it('downloads under the current login without asking for another password', async () => {
  const original = mocks.api.getMockImplementation()!;
  mocks.api.mockImplementation(async (path, body) => path === 'account/exports' ? { items: [{ id: 'export_123', state: 'ready', expires_at: 1900000000 }] } : original(path, body));
  const fetcher = vi.fn(async () => ({ ok: false, json: async () => ({ detail: { message: 'Export expired' } }) })); vi.stubGlobal('fetch', fetcher);
  await mount(); button('下载导出包').click(); await flush();
  expect(mocks.api.mock.calls.some(call => call[0] === 'security/reauthenticate')).toBe(false);
  expect(fetcher).toHaveBeenCalledWith('/api/auth/account/exports/export_123/download', expect.objectContaining({ method: 'POST' }));
  expect(root.textContent).toContain('Export expired');
});
it('opens the shared snapshot links dialog from account data', async () => {
  const fetcher = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ items: [] }) }));
  vi.stubGlobal('fetch', fetcher);
  await mount();
  button('管理分享链接').click();
  await flush();
  expect(fetcher).toHaveBeenCalledWith('/api/snapshots?scope=mine', expect.anything());
  expect(document.body.textContent).toContain('分享链接');
});
