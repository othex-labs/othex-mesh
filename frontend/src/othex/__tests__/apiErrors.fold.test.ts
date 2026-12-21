import { describe, expect, it, vi } from 'vitest';

vi.mock('../../components/ui/sonner', () => {
  const toast = Object.assign(
    vi.fn(() => 'plain'),
    { error: vi.fn(() => 'red') }
  );
  return { toast };
});

import { toast } from '../../components/ui/sonner';
import { othexHandleApiError, PROTECTED_TOAST_ID, READ_ONLY_TOAST_ID } from '../apiErrors';

describe('read-only toast fold', () => {
  it('shows one calm toast and swallows the matching red one', () => {
    othexHandleApiError(409, 'The radio is connected read-only (listen only).');
    expect(toast).toHaveBeenCalledTimes(1);
    const id = toast.error('Failed to send', {
      description: 'The radio is connected read-only (listen only).',
    });
    expect(id).toBe(READ_ONLY_TOAST_ID);
  });

  it('swallows the red toast for a protected-radio 409', () => {
    const detail =
      "The radio's own contacts and channels are protected on the server (MESHCORE_OTHEX_PROTECT_RADIO).";
    othexHandleApiError(409, detail);
    expect(toast.error('Failed to delete contact', { description: detail })).toBe(
      PROTECTED_TOAST_ID
    );
    expect(toast.error(detail)).toBe(PROTECTED_TOAST_ID);
  });

  it('keeps other error toasts', () => {
    expect(toast.error('Failed to send', { description: 'Radio not connected' })).toBe('red');
    expect(toast.error('Login failed', { description: 'Repeater is password protected' })).toBe(
      'red'
    );
  });
});
