import { createApp, h, nextTick } from 'vue';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import AccountAccessForm from '@/components/AccountAccessForm.vue';
import { __resetLocaleForTests, setLocalePreference } from '@/i18n';

const mocks = vi.hoisted(() => ({
  fetchPublicConfig: vi.fn(), login: vi.fn(), register: vi.fn(), requestEmailCode: vi.fn(),
  verifyEmailCode: vi.fn(), forgotPassword: vi.fn(), forgotPasswordConfirm: vi.fn(),
}));
vi.mock('@/composables/useAuth', () => ({
  fetchPublicConfig: mocks.fetchPublicConfig, useAuth: () => mocks,
}));
let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;
let authenticated = vi.fn();
async function flush() { for (let i = 0; i < 5; i++) { await Promise.resolve(); await nextTick(); } }
async function mount(mode: 'login' | 'register' | 'forgot' = 'login') {
  root = document.createElement('div'); document.body.appendChild(root);
  app = createApp({ render: () => h(AccountAccessForm, { mode, onAuthenticated: authenticated }) });
  app.mount(root); await flush();
}
function input(selector: string, value: string) {
  const element = root.querySelector<HTMLInputElement>(selector)!;
  element.value = value; element.dispatchEvent(new Event('input', { bubbles: true }));
}
function button(text: string) { return [...root.querySelectorAll('button')].find(b => b.textContent?.includes(text))!; }
beforeEach(() => {
  __resetLocaleForTests(); setLocalePreference("zh-CN"); vi.clearAllMocks();
  mocks.fetchPublicConfig.mockResolvedValue({ registration_mode: 'open', email_configured: true });
  mocks.requestEmailCode.mockResolvedValue({ challenge_id: 'challenge', expires_in: 180, retry_after: 0 });
  mocks.verifyEmailCode.mockResolvedValue({ signup_ticket: 'verified-ticket' });
});
afterEach(() => { app?.unmount(); app = null; root?.remove(); });

describe('account access', () => {
  it('completes a password login directly without extra verification', async () => {
    mocks.login.mockResolvedValue({ user: { id: 'u1' }, auth_session_id: 'cookie' });
    await mount(); button('密码登录').click(); await flush();
    input('input[autocomplete=username]', 'alice'); input('input[type=password]', 'secret123');
    root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush();
    expect(authenticated).toHaveBeenCalledOnce();
    expect(root.textContent).not.toMatch(/恢复码|两步验证|验证器/);
  });
  it('defaults to password login and allows switching to email code while keeping Google hidden', async () => {
    await mount();
    expect(root.textContent).toContain('邮箱或用户名');
    expect(root.querySelector('input[type=password]')).not.toBeNull();
    expect(button('密码登录').getAttribute('aria-selected')).toBe('true');
    expect([...root.querySelectorAll('[role=tab]')].map(tab => tab.textContent)).toEqual(['密码登录', '邮箱登录']);
    expect(root.textContent).not.toMatch(/google/i);
    button('邮箱登录').click(); await flush();
    expect(root.querySelector('input[type=email]')).not.toBeNull();
    expect(button('邮箱登录').getAttribute('aria-selected')).toBe('true');
  });
  it('requires an invitation only in invitation mode and keeps organization optional', async () => {
    mocks.fetchPublicConfig.mockResolvedValue({ registration_mode: 'invite_only', email_configured: true });
    await mount('register');
    expect(root.textContent).toContain('邀请码');
    const organization = root.querySelector<HTMLInputElement>('input[autocomplete=organization]')!;
    expect(organization.required).toBe(false);
    expect(organization.maxLength).toBe(200);
    expect(root.querySelector('input[type=password]')).toBeNull();
    const nickname = root.querySelector<HTMLInputElement>('input[autocomplete=nickname]')!;
    expect(nickname.required).toBe(true);
    expect(root.textContent).toContain('昵称');
    expect(root.textContent).not.toContain('昵称（选填）');
  });
  it('hides registration fields when registration is closed', async () => {
    mocks.fetchPublicConfig.mockResolvedValue({ registration_mode: 'closed', email_configured: true });
    await mount('register');
    expect(root.textContent).toContain('暂未开放注册');
    expect(root.querySelector('input')).toBeNull();
  });
  it('rejects a taken signup email before treating the code as sent', async () => {
    mocks.requestEmailCode.mockRejectedValue(new Error('邮箱已被注册'));
    await mount('register');
    input('input[type=email]', 'taken@example.test'); await flush();
    button('发送验证码').click(); await flush();
    expect(mocks.requestEmailCode).toHaveBeenCalledWith({
      email: 'taken@example.test', purpose: 'signup', invite_code: undefined,
    });
    expect(root.textContent).toContain('邮箱已被注册');
    expect(root.textContent).not.toContain('验证码已发送');
    expect(root.textContent).not.toContain('如果该邮箱可用于当前操作');
  });
  it('tells the user a signup code was sent after the address is accepted', async () => {
    await mount('register');
    input('input[type=email]', 'new@example.test'); await flush();
    button('发送验证码').click(); await flush();
    expect(root.textContent).toContain('验证码已发送，请查收邮件。');
  });
  it('retains the verified grant when final registration fails and is retried', async () => {
    mocks.register.mockRejectedValueOnce(new Error('temporary failure')).mockResolvedValueOnce({ user: { id: 'u1' } });
    await mount('register');
    input('input[type=email]', 'new@example.test'); await flush();
    button('发送验证码').click(); await flush();
    input('input[autocomplete=one-time-code]', '123456'); await flush();
    root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush();
    expect(root.textContent).toContain('temporary failure');
    root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush();
    expect(mocks.verifyEmailCode).toHaveBeenCalledTimes(1);
    expect(mocks.register).toHaveBeenCalledTimes(2);
    expect(mocks.register.mock.calls[1][0].signup_ticket).toBe('verified-ticket');
  });
});

it('uses the shared pill switch, keeps the code field visible and supports keyboard switching', async () => {
  await mount();
  button('邮箱登录').click(); await flush();
  const switcher = root.querySelector('[role=tablist]')!;
  expect(switcher.classList.contains('atlas-pill-switch')).toBe(true);
  const tabs = switcher.querySelectorAll<HTMLButtonElement>('[role=tab]');
  expect(tabs[1].getAttribute('aria-selected')).toBe('true');
  const code = root.querySelector<HTMLInputElement>('input[autocomplete=one-time-code]')!;
  expect(code).not.toBeNull();
  expect(code.closest('.field-input-wrap')?.querySelector('.send-code')).not.toBeNull();
  tabs[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
  await flush();
  expect(tabs[0].getAttribute('aria-selected')).toBe('true');
  expect(document.activeElement).toBe(tabs[0]);
  expect(root.querySelector('input[autocomplete=current-password]')?.classList.contains('field-input')).toBe(true);
});

it('restores the original password visibility control and login button treatment', async () => {
  await mount(); button('密码登录').click(); await flush();
  const password = root.querySelector<HTMLInputElement>('input[autocomplete=current-password]')!;
  expect(password.type).toBe('password');
  root.querySelector<HTMLButtonElement>('button[aria-label="显示密码"]')!.click(); await flush();
  expect(password.type).toBe('text');
  expect(root.querySelector('button[type=submit]')?.classList.contains('login-btn')).toBe(true);
  expect(root.querySelectorAll('.atlas-input, .atlas-btn')).toHaveLength(0);
});
