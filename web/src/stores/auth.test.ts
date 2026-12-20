import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { clearMintedRawUrls, mintRawUrlGet } from '@/lib/workspaceRawUrl';
import { useAuthStore } from './auth';

beforeEach(() => {
  localStorage.clear();
  clearMintedRawUrls();
  setActivePinia(createPinia());
});
afterEach(() => {
  vi.restoreAllMocks();
});

describe('browser account state', () => {
  it('clears legacy persistent credentials rather than trusting cached identity', () => {
    localStorage.setItem('auth_session_id', 'session_old-secret');
    localStorage.setItem('csrf_token', 'old-csrf');
    localStorage.setItem('username', 'cached-user');
    const store = useAuthStore();
    expect(store.authSessionId).toBeNull();
    expect(localStorage.getItem('auth_session_id')).toBeNull();
    expect(localStorage.getItem('csrf_token')).toBeNull();
  });
  it('does not persist login or CSRF secrets when state is updated', () => {
    const store = useAuthStore();
    store.setSession('cookie', 'alice', 'csrf-secret', 'user', 'Alice', null, 'u1');
    expect(store.authSessionId).toBe('cookie');
    expect(localStorage.getItem('auth_session_id')).toBeNull();
    expect(localStorage.getItem('csrf_token')).toBeNull();
  });
  it('purges minted raw URL cache on clear and on account switch even with cookie sentinel', async () => {
    let calls = 0;
    const futureSec = Math.floor(Date.now() / 1000) + 3600;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      calls += 1;
      return new Response(
        JSON.stringify({ url: `/api/filesystem/raw?token=t${calls}`, expires_at: futureSec }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });

    const store = useAuthStore();
    store.setSession('cookie', 'alice', 'csrf1', 'user', 'Alice', null, 'u1');
    const url1 = await mintRawUrlGet({ path: '/workspace/a.png', authToken: 'cookie', sessionId: 's1' });
    expect(url1).toContain('token=t1');
    // Second call hits cache.
    const url1Cached = await mintRawUrlGet({ path: '/workspace/a.png', authToken: 'cookie', sessionId: 's1' });
    expect(url1Cached).toBe(url1);
    expect(calls).toBe(1);

    // Switching account under the same "cookie" sentinel must evict cached URLs.
    store.setSession('cookie', 'bob', 'csrf2', 'user', 'Bob', null, 'u2');
    const url2 = await mintRawUrlGet({ path: '/workspace/a.png', authToken: 'cookie', sessionId: 's1' });
    expect(url2).toContain('token=t2');
    expect(calls).toBe(2);

    // Clearing auth must also evict cached URLs.
    store.clear();
    const url3 = await mintRawUrlGet({ path: '/workspace/a.png', authToken: 'cookie', sessionId: 's1' });
    expect(url3).toContain('token=t3');
    expect(calls).toBe(3);

    // An in-flight mint started before clear() must not repopulate cache after clear().
    let releaseStale!: () => void;
    const staleGate = new Promise<void>((resolve) => {
      releaseStale = resolve;
    });
    vi.spyOn(globalThis, 'fetch')
      .mockImplementationOnce(async () => {
        await staleGate;
        return new Response(
          JSON.stringify({ url: '/api/filesystem/raw?token=stale', expires_at: futureSec }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      })
      .mockImplementationOnce(async () => {
        return new Response(
          JSON.stringify({ url: '/api/filesystem/raw?token=fresh', expires_at: futureSec }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      });

    store.clear();
    const inflight = mintRawUrlGet({ path: '/workspace/b.png', authToken: 'cookie', sessionId: 's1' });
    store.clear();
    releaseStale();
    await inflight;
    const nextUrl = await mintRawUrlGet({ path: '/workspace/b.png', authToken: 'cookie', sessionId: 's1' });
    expect(nextUrl).toContain('token=fresh');
  });
});
