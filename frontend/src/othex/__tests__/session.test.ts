import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  handleSocketClose,
  loginEnabled,
  loginUrl,
  resetSessionStateForTests,
  sessionEnded,
  signOut,
} from '../session';

const res = (status: number, type: ResponseType = 'basic') => ({ status, type }) as Response;

beforeEach(() => {
  resetSessionStateForTests();
});

describe('othex session end', () => {
  it('builds a relative login url that returns to the current view', () => {
    expect(loginUrl({ pathname: '/', search: '', hash: '#othex/map' })).toBe(
      './othex/login?next=%2F%23othex%2Fmap'
    );
  });

  it('goes to login on close code 4401 without asking the server', async () => {
    const f = vi.fn();
    const nav = vi.fn();
    expect(await handleSocketClose(4401, f as unknown as typeof fetch, nav)).toBe(true);
    expect(nav).toHaveBeenCalledOnce();
    expect(f).not.toHaveBeenCalled();
  });

  it('asks the server after a plain close and signs out on 401 or a login redirect', async () => {
    const nav = vi.fn();
    const f401 = vi.fn().mockResolvedValue(res(401));
    expect(await handleSocketClose(1006, f401 as unknown as typeof fetch, nav)).toBe(true);
    expect(f401.mock.calls[0][0]).toBe('./api/health');
    const fRedirect = vi.fn().mockResolvedValue(res(0, 'opaqueredirect'));
    expect(await sessionEnded(fRedirect as unknown as typeof fetch)).toBe(true);
  });

  it('keeps reconnecting when the server is fine or unreachable', async () => {
    const nav = vi.fn();
    const ok = vi.fn().mockResolvedValue(res(200));
    expect(await handleSocketClose(1006, ok as unknown as typeof fetch, nav)).toBe(false);
    const down = vi.fn().mockRejectedValue(new TypeError('offline'));
    expect(await handleSocketClose(1006, down as unknown as typeof fetch, nav)).toBe(false);
    expect(nav).not.toHaveBeenCalled();
  });
});

describe('othex sign out', () => {
  it('posts the relative logout path, then shows the login page', async () => {
    const f = vi.fn().mockResolvedValue(res(200));
    const nav = vi.fn();
    expect(await signOut(f as unknown as typeof fetch, nav)).toBe(true);
    expect(f).toHaveBeenCalledWith(
      './api/othex/logout',
      expect.objectContaining({ method: 'POST' })
    );
    expect(nav).toHaveBeenCalledOnce();
  });

  it('still shows the login page when the server could not save the sign-out', async () => {
    const nav = vi.fn();
    const f = vi.fn().mockResolvedValue(res(500));
    expect(await signOut(f as unknown as typeof fetch, nav)).toBe(true);
    expect(nav).toHaveBeenCalledOnce();
  });

  it('stays put when the server cannot be reached', async () => {
    const nav = vi.fn();
    const down = vi.fn().mockRejectedValue(new TypeError('offline'));
    expect(await signOut(down as unknown as typeof fetch, nav)).toBe(false);
    expect(nav).not.toHaveBeenCalled();
  });

  it('asks once whether password login is on', async () => {
    const f = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ login: true }) });
    expect(await loginEnabled(f as unknown as typeof fetch)).toBe(true);
    expect(await loginEnabled(f as unknown as typeof fetch)).toBe(true);
    expect(f).toHaveBeenCalledOnce();
    expect(f.mock.calls[0][0]).toBe('./api/othex/session');
  });

  it('treats no login, an error or no answer as off, and asks again after a network error', async () => {
    const off = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ login: false }) });
    expect(await loginEnabled(off as unknown as typeof fetch)).toBe(false);
    resetSessionStateForTests();
    const denied = vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) });
    expect(await loginEnabled(denied as unknown as typeof fetch)).toBe(false);
    resetSessionStateForTests();
    const down = vi.fn().mockRejectedValue(new TypeError('offline'));
    expect(await loginEnabled(down as unknown as typeof fetch)).toBe(false);
    const on = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ login: true }) });
    expect(await loginEnabled(on as unknown as typeof fetch)).toBe(true);
  });
});
