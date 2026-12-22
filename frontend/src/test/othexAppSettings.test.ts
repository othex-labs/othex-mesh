import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '../api';
import { useAppSettings } from '../hooks/useAppSettings';
import type { AppSettings } from '../types';

const settings = (flood_scope: string) => ({ flood_scope }) as AppSettings;

afterEach(() => vi.restoreAllMocks());

describe('app settings saved on the server but not taken by the radio', () => {
  it('shows what the server holds and still reports the error', async () => {
    const read = vi.spyOn(api, 'getSettings').mockResolvedValue(settings(''));
    vi.spyOn(api, 'updateSettings').mockRejectedValue(new Error('The radio did not confirm it'));
    const { result } = renderHook(() => useAppSettings());
    await act(() => result.current.fetchAppSettings());
    read.mockResolvedValue(settings('#West'));
    await act(async () => {
      await expect(
        result.current.handleSaveAppSettings({ flood_scope: 'West' }, 'ab')
      ).rejects.toThrow('did not confirm');
    });
    await waitFor(() => expect(result.current.appSettings?.flood_scope).toBe('#West'));
  });
});
