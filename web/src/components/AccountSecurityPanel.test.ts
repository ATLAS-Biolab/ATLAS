import { createApp, h, nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import AccountSecurityPanel from './AccountSecurityPanel.vue';
import { useAuthStore } from '@/stores/auth';
import { __resetLocaleForTests, setLocalePreference } from '@/i18n';
const replace = vi.hoisted(() => vi.fn());
vi.mock('vue-router', () => ({ useRouter: () => ({ replace }) }));
let app: ReturnType<typeof createApp> | null;
let root: HTMLElement;
async function flush() { for (let i = 0; i < 10; i++) { await Promise.resolve(); await nextTick(); } }
function input(selector: string, value: string) {
  const el = root.querySelector<HTMLInputElement>(selector)!; el.value = value;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
function button(text: string) { return [...root.querySelectorAll('button')].find(b => b.textContent?.includes(text))!; }
beforeEach(() => {
  localStorage.clear(); setActivePinia(createPinia()); __resetLocaleForTests(); setLocalePreference('zh-CN');
  replace.mockReset(); useAuthStore().setSession('cookie', 'alice', 'csrf');
});
afterEach(() => { app?.unmount(); root?.remove(); vi.unstubAllGlobals(); });
it('lets a passwordless account verify its email and set a password without an old password', async () => {
  const fetcher = vi.fn(async (url: string) => {
    const path = url.split('/security/')[1];
    const result: Record<string, unknown> = {
      status: { email: 'alice@example.test', has_password: false, email_verified: true },
      'reauth-code': { challenge_id: 'proof-challenge', retry_after: 0 },
      reauthenticate: { reauth_token: 'sensitive-receipt' },
      password: { status: 'ok', reauth_required: true },
    };
    return new Response(JSON.stringify(result[path]));
  });
  vi.stubGlobal('fetch', fetcher);
  root = document.createElement('div'); document.body.appendChild(root);
  app = createApp({ render: () => h(AccountSecurityPanel) }); app.mount(root); await flush();
  expect(root.textContent).not.toContain('已设置密码');
  expect(root.textContent).not.toContain('尚未绑定邮箱');
  expect(root.textContent).not.toContain('完成后旧登录会失效');
  button('设置密码').click(); await flush();
  expect(root.querySelector('input[autocomplete=current-password]')).toBeNull();
  expect(root.textContent).not.toMatch(/两步验证|恢复码|验证器/);
  button('发送验证码').click(); await flush();
  input('input[autocomplete=one-time-code]', '123456');
  input('input[autocomplete=new-password]', 'newpass456');
  const passwords = root.querySelectorAll<HTMLInputElement>('input[autocomplete=new-password]');
  passwords[1].value = 'newpass456'; passwords[1].dispatchEvent(new Event('input', { bubbles: true }));
  root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush();
  const last = fetcher.mock.calls.at(-1)!;
  expect(last[0]).toBe('/api/auth/security/password');
  expect(useAuthStore().authSessionId).toBeNull();
  expect(replace).toHaveBeenCalledWith('/login');
  expect(JSON.stringify(localStorage)).not.toContain('sensitive-receipt');
});
