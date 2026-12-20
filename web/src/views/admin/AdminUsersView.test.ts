import { createApp, h, nextTick } from 'vue';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AdminUsersView from './AdminUsersView.vue';
import { __resetAdminConfigForTests } from '@/composables/useAdminConfig';
import { __resetLocaleForTests, setLocalePreference, t } from '@/i18n';
vi.mock('@/composables/useAuth', () => ({ authHeaders: () => ({}), formatApiError: (d: any, f: string) => d?.message || f }));
vi.mock('@/components/RegistrationInvitesPanel.vue', () => ({ default: { render: () => null } }));
vi.mock('@/components/AdminUserChangeDialog.vue', () => ({ default: { render: () => null } }));
vi.mock('@/components/AdminUserDetailDialog.vue', () => ({ default: { render: () => null } }));
let app: ReturnType<typeof createApp> | null, root: HTMLElement;
const fetchMock = vi.fn();
async function flush() { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick(); } }
const user = {
  id: 'user_123',
  username: 'u914f8c5c5a',
  nickname: 'Worker',
  email: 'worker@example.test',
  organization: 'Test Lab',
  role: 'user',
  is_active: true,
  is_banned: false,
  created_at: '2026-10-23T01:00:00+00:00',
  updated_at: '2026-10-23T01:00:00+00:00',
  storage: {
    used_bytes: 623 * 1024 * 1024,
    quota_bytes: 5 * 1024 ** 3,
    quota_source: 'custom',
    quota_mode: 'custom',
    custom_quota_bytes: 5 * 1024 ** 3,
    file_count: 12,
    scanned_at: '2026-10-23T01:00:00+00:00',
    pending: false,
  },
};
const configResponse = () => ({ ok: true, json: async () => ({ effective: { 'storage.default_quota_bytes': null }, overrides: {}, schema: [], ops_readonly: {} }) });
const response = (name = 'Worker') => ({ ok: true, json: async () => ({ items: [{ ...user, nickname: name }], total: 45, page: 1, page_size: 20 }) });
let userFetchHandler: (url: string, init?: RequestInit) => unknown = () => response();
const userCalls = () => fetchMock.mock.calls.filter(([url]) => !String(url).includes('/api/auth/admin/config'));
async function mount() { root = document.createElement('div'); document.body.append(root); app = createApp({ render: () => h(AdminUsersView) }); app.mount(root); await flush(); }
beforeEach(() => { __resetAdminConfigForTests(); __resetLocaleForTests(); setLocalePreference('zh-CN'); userFetchHandler = () => response(); fetchMock.mockReset(); fetchMock.mockImplementation((url: string, init?: RequestInit) => Promise.resolve(String(url).includes('/api/auth/admin/config') ? configResponse() : userFetchHandler(url, init))); vi.stubGlobal('fetch', fetchMock); });
afterEach(() => { app?.unmount(); root?.remove(); __resetAdminConfigForTests(); vi.unstubAllGlobals(); });
it('shows retirement inside the overflow menu for an active account and disables it after deletion starts', async () => {
  await mount();
  root.querySelector<HTMLButtonElement>('[data-user-menu="user_123"]')!.click(); await flush();
  const retire = [...document.body.querySelectorAll<HTMLButtonElement>('.user-row-menu [role="menuitem"]')].find((button) => button.textContent?.trim() === '注销')!;
  expect(retire.disabled).toBe(false);
  app?.unmount(); root.remove();
  userFetchHandler = () => ({ ok: true, json: async () => ({ items: [{ ...user, account_state: 'deleted' }], total: 1, page: 1, page_size: 20 }) });
  await mount();
  root.querySelector<HTMLButtonElement>('[data-user-menu="user_123"]')!.click(); await flush();
  const disabledRetire = [...document.body.querySelectorAll<HTMLButtonElement>('.user-row-menu [role="menuitem"]')].find((button) => button.textContent?.trim() === '注销')!;
  expect(disabledRetire.disabled).toBe(true);
  expect(root.textContent).toContain('已注销');
});
it('renders compact storage usage and updates direct quota mode through the quota popover', async () => {
  await mount();
  expect(root.querySelector('.storage-used')?.textContent).toBe('623 MB');
  expect(root.querySelector('.storage-limit')?.textContent).toContain('5.0 GB');
  expect(root.querySelector('.storage-bar')).not.toBeNull();
  root.querySelector<HTMLButtonElement>('[data-storage-trigger="user_123"]')!.click(); await flush();
  const opts = [...document.body.querySelectorAll<HTMLButtonElement>('.storage-pop-opt')];
  expect(opts).toHaveLength(3);
  const unlimitedBtn = opts.find((btn) => btn.textContent?.includes(t('admin.quota.unlimited')))!;
  unlimitedBtn.click(); await flush();
  const putCall = fetchMock.mock.calls.find(([url, init]) => String(url).includes('/storage-quota') && init?.method === 'PUT');
  expect(putCall).toBeTruthy();
  expect(JSON.parse(putCall![1].body)).toEqual({ mode: 'unlimited', quota_bytes: null });
});
it('uses server totals and fetches the next page', async () => {
  await mount();
  expect(userCalls()[0][0]).toContain('page=1&page_size=20'); expect(root.textContent).toContain('45');
  expect(root.querySelectorAll('tbody tr')).toHaveLength(1);
  root.querySelector<HTMLButtonElement>(`button[aria-label="${t('common.nextPage')}"]`)!.click(); await flush();
  expect(userCalls().at(-1)![0]).toContain('page=2');
});
it('sends search and filters together and resets pagination', async () => {
  await mount(); root.querySelector<HTMLButtonElement>(`button[aria-label="${t('common.nextPage')}"]`)!.click(); await flush();
  const input = root.querySelector<HTMLInputElement>('.user-filters input')!; input.value = 'Lab_%'; input.dispatchEvent(new Event('input', { bubbles: true }));
  root.querySelector<HTMLButtonElement>('[data-filter="role"] .atlas-select-trigger')!.click(); await flush();
  [...document.body.querySelectorAll<HTMLButtonElement>('.atlas-select-option')].find((item) => item.textContent?.includes(t('admin.users.roleAdmin')))!.click(); await flush();
  root.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })); await flush();
  const url = new URL(userCalls().at(-1)![0], 'http://test.local');
  expect(url.searchParams.get('page')).toBe('1'); expect(url.searchParams.get('q')).toBe('Lab_%'); expect(url.searchParams.get('role')).toBe('admin');
});
it('ignores older responses and cancels requests on unmount', async () => {
  let resolveOld!: (value: unknown) => void;
  let first = true;
  userFetchHandler = () => { if (first) { first = false; return new Promise(resolve => { resolveOld = resolve; }); } return response(); };
  await mount();
  root.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true })); await flush(); expect(root.textContent).toContain('Worker');
  expect(root.textContent).not.toContain('u914f8c5c5a');
  resolveOld(response('stale-result')); await flush(); expect(root.textContent).not.toContain('stale-result');
  const signal = userCalls().at(-1)![1].signal; app!.unmount(); app = null; expect(signal.aborted).toBe(true);
});
it('falls back to username when nickname is empty and only shows unverified email note', async () => {
  userFetchHandler = () => ({
    ok: true,
    json: async () => ({
      items: [
        { ...user, id: 'u_verified', username: 'LP12138', nickname: '', email_verified: true },
        { ...user, id: 'u_unverified', username: 'u_raw', nickname: 'Demo', email_verified: false },
      ],
      total: 2,
      page: 1,
      page_size: 20,
    }),
  });
  await mount();
  expect(root.textContent).toContain('LP12138');
  expect(root.textContent).not.toContain('邮箱已验证');
  expect(root.textContent).toContain('邮箱未验证');
});
