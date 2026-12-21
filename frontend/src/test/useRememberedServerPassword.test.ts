import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import { useRememberedServerPassword } from '../hooks/useRememberedServerPassword';

const KEY = 'aa'.repeat(32);
const STORED = `remoteterm-server-password:room:${KEY}`;

describe('useRememberedServerPassword', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('Othex: forgets the password after a confirmed login when Remember is off', () => {
    const { result, unmount } = renderHook(() => useRememberedServerPassword('room', KEY));

    act(() => {
      result.current.setPassword('room-secret');
      result.current.persistAfterLogin('room-secret', true);
    });

    expect(result.current.password).toBe('');
    expect(localStorage.getItem(STORED)).toBeNull();
    unmount();

    const { result: remounted } = renderHook(() => useRememberedServerPassword('room', KEY));
    expect(remounted.current.password).toBe('');
    expect(remounted.current.rememberPassword).toBe(false);
  });

  it('Othex: a failed login keeps the field for Retry but stores nothing, even with Remember on', () => {
    const { result } = renderHook(() => useRememberedServerPassword('room', KEY));

    act(() => {
      result.current.setRememberPassword(true);
      result.current.setPassword('wrong-secret');
    });
    act(() => result.current.persistAfterLogin('wrong-secret', false));

    expect(result.current.password).toBe('wrong-secret');
    expect(localStorage.getItem(STORED)).toBeNull();
  });

  it('keeps the opt-in Remember password after a confirmed login', () => {
    const { result, unmount } = renderHook(() => useRememberedServerPassword('room', KEY));

    act(() => {
      result.current.setRememberPassword(true);
      result.current.setPassword('room-secret');
    });
    act(() => result.current.persistAfterLogin('room-secret', true));

    expect(JSON.parse(localStorage.getItem(STORED) ?? '{}')).toEqual({ password: 'room-secret' });
    unmount();
    const { result: remounted } = renderHook(() => useRememberedServerPassword('room', KEY));
    expect(remounted.current.password).toBe('room-secret');
    expect(remounted.current.rememberPassword).toBe(true);
  });
});
