import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { api } from '../api';
import { useRadioControl } from '../hooks/useRadioControl';
import {
  resetRadioChoice,
  setRadiosState,
  type OthexRadio,
  type OthexRadiosState,
} from '../othex/radioChoice';
import type { RadioConfig } from '../types';

afterEach(() => vi.restoreAllMocks());

describe('useRadioControl', () => {
  it('says that the settings may be old when they were not read after a save', async () => {
    const config = { name: 'Acme Ridge', public_key: 'aa' } as RadioConfig;
    const read = vi.spyOn(api, 'getRadioConfig').mockResolvedValue(config);
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { result } = renderHook(() => useRadioControl());
    await act(() => result.current.fetchConfig());
    expect(result.current.config).toEqual(config);
    expect(result.current.configError).toBeNull();

    vi.spyOn(api, 'updateRadioConfig').mockRejectedValue(new Error('No answer.'));
    read.mockRejectedValue(new Error('Not certain.'));
    await act(async () => {
      await expect(result.current.handleSaveConfig({ name: 'x' })).rejects.toThrow('No answer.');
    });
    expect(result.current.config).toEqual(config);
    expect(result.current.configError).toBe('Not certain.');

    read.mockResolvedValue({ ...config, name: 'x' });
    await act(() => result.current.fetchConfig());
    expect(result.current.configError).toBeNull();
  });

  it('reads the settings again also when a new private key was not confirmed', async () => {
    const read = vi
      .spyOn(api, 'getRadioConfig')
      .mockResolvedValue({ name: 'Acme Ridge', public_key: 'bb' } as RadioConfig);
    vi.spyOn(api, 'setPrivateKey').mockRejectedValue(new Error('No answer.'));
    const { result } = renderHook(() => useRadioControl());
    await act(async () => {
      await expect(result.current.handleSetPrivateKey('cd')).rejects.toThrow('No answer.');
    });
    expect(read).toHaveBeenCalledTimes(1);
    expect(result.current.config?.public_key).toBe('bb');
  });

  it('keeps the newest settings when an older read answers last', async () => {
    const old = { name: 'Old', public_key: 'aa' } as RadioConfig;
    const now = { name: 'New', public_key: 'aa' } as RadioConfig;
    let answerOld: (c: RadioConfig) => void = () => {};
    let failOld: (e: Error) => void = () => {};
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(api, 'getRadioConfig')
      .mockImplementationOnce(() => new Promise((resolve) => (answerOld = resolve)))
      .mockResolvedValueOnce(now)
      .mockImplementationOnce(() => new Promise((_, reject) => (failOld = reject)))
      .mockResolvedValueOnce(now);
    const { result } = renderHook(() => useRadioControl());
    const first = result.current.fetchConfig();
    await act(() => result.current.fetchConfig());
    await act(async () => {
      answerOld(old);
      await first;
    });
    expect(result.current.config).toEqual(now);

    const third = result.current.fetchConfig();
    await act(() => result.current.fetchConfig());
    await act(async () => {
      failOld(new Error('Too late.'));
      await third;
    });
    expect(result.current.configError).toBeNull();
  });

  it('reads the radios again after a new name, which the message box counts', async () => {
    const one = { id: 1, label: 'Base', is_primary: true, online: true } as OthexRadio;
    const list = (radios: OthexRadio[]): OthexRadiosState => ({
      profile: { name: 'Fern', updated_at: 1 },
      radios,
      read_only: false,
      note: '',
    });
    const both = list([one, { ...one, id: 2, label: 'Ridge', is_primary: false }]);
    const fetchMock = vi.fn(() =>
      Promise.resolve({ ok: true, json: () => Promise.resolve(both) } as Response)
    );
    vi.stubGlobal('fetch', fetchMock);
    const config = { name: 'Acme Ridge', public_key: 'aa' } as RadioConfig;
    vi.spyOn(api, 'getRadioConfig').mockResolvedValue(config);
    vi.spyOn(api, 'updateRadioConfig').mockResolvedValue(config);
    const { result } = renderHook(() => useRadioControl());

    act(() => setRadiosState(list([one])));
    await act(() => result.current.handleSaveConfig({ name: 'Hill' }));
    act(() => setRadiosState(both));
    await act(() => result.current.handleSaveConfig({ tx_power: 20 }));
    expect(fetchMock).not.toHaveBeenCalled();
    await act(() => result.current.handleSaveConfig({ name: 'Hill' }));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    act(() => resetRadioChoice());
    vi.unstubAllGlobals();
  });
});
