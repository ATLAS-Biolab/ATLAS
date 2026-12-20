import { createApp, h, nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import SettingsDialog from './SettingsDialog.vue';
import { useAuthStore } from '@/stores/auth';
import { __resetLocaleForTests, setLocalePreference } from '@/i18n';

const replace = vi.hoisted(() => vi.fn());
vi.mock('vue-router', () => ({ useRouter: () => ({ currentRoute: { value: { path: '/projects' } }, push: vi.fn(), replace }) }));
let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;
let fetcher: ReturnType<typeof vi.fn>;
let closed = false;
let savedLevel = 'auto';

async function flush() {
  for (let i = 0; i < 15; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

function button(text: string) {
  return [...root.querySelectorAll('button')].find(el => el.textContent?.trim() === text)!;
}

async function mount() {
  closed = false;
  root = document.createElement('div');
  document.body.appendChild(root);
  app = createApp({ render: () => h(SettingsDialog, { open: true, onClose: () => { closed = true; } }) });
  app.mount(root);
  await flush();
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  __resetLocaleForTests();
  setLocalePreference('zh-CN');
  replace.mockReset();
  savedLevel = 'auto';
  useAuthStore().setSession('cookie', 'alice', 'csrf');
  fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    const method = (init?.method || 'GET').toUpperCase();
    let body: unknown = {};
    if (url === '/api/auth/me') {
      body = {
        user: {
          username: 'alice',
          nickname: 'Alice',
          email: 'alice@example.test',
          email_verified: true,
          organization: '研究所',
          preferences: { tool_permission_level: savedLevel, dream_enabled: true },
        },
      };
    }
    if (url === '/api/auth/profile') body = { user: { nickname: 'Alice', organization: '新单位' } };
    if (url === '/api/auth/security/status') body = { email: 'alice@example.test', email_verified: true, has_password: true };
    if (url === '/api/auth/tool-permission-level' && method === 'PUT') {
      const parsed = JSON.parse(String(init?.body || '{}'));
      savedLevel = parsed.level;
      body = { level: savedLevel };
    }
    if (url.startsWith('/api/auth/auto-approved-tools') && method === 'DELETE') {
      body = { tools: [] };
    }
    if (url === '/api/filesystem/quota') {
      body = { used_bytes: 1024 * 1024, quota_bytes: 5 * 1024 ** 3, quota_source: 'default', file_count: 2, scanned_at: '2026-12-02T00:00:00Z', pending: false };
    }
    if (url.startsWith('/api/usage')) {
      body = { username: 'alice', prompt_tokens: 4000, completion_tokens: 1000, total_tokens: 5000, cached_tokens: 500, calls: 2, buckets: [] };
    }
    if (url === '/api/auth/logout-all') {
      expect(init?.method).toBe('POST');
      expect(JSON.parse(String(init?.body || '{}'))).toEqual({ include_current: true });
      body = { status: 'ok', revoked_count: 2, signed_out: true };
    }
    return new Response(JSON.stringify(body));
  });
  vi.stubGlobal('fetch', fetcher);
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  vi.unstubAllGlobals();
});

it('shows editable profile and change email without verification or data deletion entries', async () => {
  await mount();
  expect(root.textContent).toContain('alice@example.test');
  expect(root.textContent).not.toContain('用户名');
  expect(root.textContent).not.toMatch(/邮箱尚未验证|邮箱已验证|验证邮箱|数据与注销|导出数据|注销账号/);
  const inputs = root.querySelectorAll<HTMLInputElement>('.profile-form input');
  expect([...inputs].map(el => el.readOnly)).toEqual([false, false]);
  inputs[1].value = '新单位';
  inputs[1].dispatchEvent(new Event('input', { bubbles: true }));
  inputs[1].dispatchEvent(new Event('blur'));
  await flush();
  const saved = fetcher.mock.calls.find(call => call[0] === '/api/auth/profile')!;
  expect(JSON.parse((saved as unknown as [string, RequestInit])[1].body as string)).toEqual({ nickname: 'Alice', organization: '新单位' });
  expect(root.textContent).not.toContain('保存资料');
  expect(root.textContent).not.toContain('尚未绑定邮箱');
  expect(root.textContent).not.toContain('完成后旧登录会失效');
  expect(root.textContent).not.toContain('个人模型');
  button('更改邮箱').click();
  await flush();
  expect(root.querySelector('.security-form input[type=email]')).not.toBeNull();
  expect(fetcher.mock.calls.some(call => call[0] === '/api/auth/security/status')).toBe(true);
});

it('replaces account security tab with general tab containing dream preference and logout all', async () => {
  await mount();
  const navLabels = [...root.querySelectorAll('.settings-nav-item')].map(el => el.textContent?.trim());
  expect(navLabels).toEqual(['个人资料', '用量', '外观', '权限', '通用']);

  button('外观').click();
  await flush();
  expect(root.textContent).toContain('主题');
  expect(root.textContent).toContain('语言');
  expect(root.textContent).not.toContain('助手后台整理');

  button('通用').click();
  await flush();
  expect(root.textContent).toContain('助手后台整理（Dream）');
  expect(root.textContent).toContain('退出所有设备');
  expect(root.textContent).toContain('退出该账号在所有设备上的登录状态');

  button('全部退出').click();
  await flush();
  const confirmDialog = root.querySelector('[aria-label="退出所有设备"]')!;
  expect(confirmDialog).not.toBeNull();
  const confirmBtn = [...confirmDialog.querySelectorAll('button')].find(el => el.textContent?.trim() === '全部退出')!;
  confirmBtn.click();
  await flush();

  expect(fetcher.mock.calls.at(-1)?.[0]).toBe('/api/auth/logout-all');
  expect(useAuthStore().authSessionId).toBeNull();
  expect(useAuthStore().revokeNotice).toBeNull();
  expect(closed).toBe(true);
  expect(replace).toHaveBeenCalledWith('/login');
});

it('shows clean 2-mode permission tab without raw tool cards and resets remembered approvals', async () => {
  await mount();
  button('权限').click();
  await flush();

  expect(root.querySelector('.settings-note')).toBeNull();
  expect(root.querySelector('.auto-approved-list')).toBeNull();
  expect(fetcher.mock.calls.some(([url]) => url === '/api/auth/auto-approved-tools')).toBe(false);

  const modes = [...root.querySelectorAll<HTMLButtonElement>('.perm-mode')];
  expect(modes).toHaveLength(2);
  expect(modes[0].getAttribute('aria-checked')).toBe('true');
  expect(modes[1].getAttribute('aria-checked')).toBe('false');

  modes[1].click();
  await nextTick();
  const form = root.querySelector<HTMLFormElement>('.settings-form')!;
  form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
  await flush();
  const putCall = fetcher.mock.calls.find(
    ([url, init]) => url === '/api/auth/tool-permission-level' && init?.method === 'PUT',
  );
  expect(putCall).toBeTruthy();
  expect(JSON.parse(String((putCall as [string, RequestInit])[1].body))).toEqual({ level: 'confirm' });

  const resetBtn = root.querySelector<HTMLButtonElement>('[data-testid="reset-auto-approved"]')!;
  resetBtn.click();
  await flush();
  expect(
    fetcher.mock.calls.some(
      ([url, init]) => url === '/api/auth/auto-approved-tools' && init?.method === 'DELETE',
    ),
  ).toBe(true);
  expect(root.textContent).toContain('已重置免确认记录');
});

it('shows both storage quota and personal token usage under the usage tab', async () => {
  await mount();
  button('用量').click();
  await flush();

  expect(root.textContent).toContain('存储空间');
  expect(root.textContent).toContain('Token 用量');
  expect(root.textContent).toContain('5.0');
  expect(root.textContent).toContain('2 次调用');
});
