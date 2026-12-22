import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const toastMock = vi.hoisted(() => vi.fn());
vi.mock('../../components/ui/sonner', () => ({ toast: toastMock }));

import {
  PROTECTED_TOAST_ID,
  READ_ONLY_TOAST_ID,
  othexDetailText,
  othexHandleApiError,
  resetOthexApiErrorState,
} from '../apiErrors';
import { channelRef } from '../channelRef';

describe('othexHandleApiError', () => {
  const assign = vi.fn();
  const originalLocation = window.location;

  beforeEach(() => {
    toastMock.mockReset();
    assign.mockReset();
    resetOthexApiErrorState();
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...originalLocation, pathname: '/', search: '', hash: '#channel/abc', assign },
    });
  });

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation });
  });

  it('shows one calm toast for read-only 409s', () => {
    const detail =
      'The radio is connected read-only (listen only). Sending and radio changes are switched off on the server.';
    othexHandleApiError(409, detail);
    othexHandleApiError(409, detail);
    expect(toastMock).toHaveBeenCalledTimes(2);
    expect(toastMock).toHaveBeenCalledWith(
      'Listen only',
      expect.objectContaining({ id: READ_ONLY_TOAST_ID })
    );
  });

  it('shows a clear Protected toast for protected-radio 409s', () => {
    othexHandleApiError(
      409,
      "The radio's own contacts and channels are protected on the server (MESHCORE_OTHEX_PROTECT_RADIO). Change them on the radio, or turn protection off."
    );
    expect(toastMock).toHaveBeenCalledTimes(1);
    expect(toastMock).toHaveBeenCalledWith(
      'Protected',
      expect.objectContaining({ id: PROTECTED_TOAST_ID })
    );
  });

  it('ignores other 409 conflicts and other errors', () => {
    othexHandleApiError(409, 'Channel already exists');
    othexHandleApiError(500, 'read-only');
    expect(toastMock).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it('sends an ended session back to the login page once', () => {
    othexHandleApiError(401, 'Login required');
    othexHandleApiError(401, 'Login required');
    expect(assign).toHaveBeenCalledTimes(1);
    expect(assign).toHaveBeenCalledWith('./othex/login?next=%2F%23channel%2Fabc');
  });

  it('never puts a channel key in the login link (it names the channel by its ref)', () => {
    const key = '8B3387E9C5CDEA6AC9E5EDBAA115CD72';
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        ...originalLocation,
        pathname: '/',
        search: '',
        hash: `#channel/${key}/test`,
        assign,
      },
    });
    othexHandleApiError(401, 'Login required');
    const url = String(assign.mock.calls[0][0]);
    expect(url).not.toMatch(/8b3387e9c5cdea6ac9e5edbaa115cd72/i);
    expect(decodeURIComponent(url.split('next=')[1])).toBe(`/#channel/${channelRef(key)}/test`);
  });

  it('leaves core basic-auth 401s alone', () => {
    othexHandleApiError(401, 'Unauthorized');
    expect(assign).not.toHaveBeenCalled();
  });
});

describe('othexDetailText', () => {
  it('shows the reasons of a refused value as text', () => {
    expect(othexDetailText('Radio is offline')).toBe('Radio is offline');
    expect(
      othexDetailText([
        { type: 'value_error', loc: ['body', 'radio'], msg: 'Value error, Too many decimals' },
        { type: 'less_than_equal', loc: ['body', 'lat'], msg: 'Input should be at most 90' },
      ])
    ).toBe('Too many decimals. Input should be at most 90');
    expect(othexDetailText([{}])).toBe('Not accepted');
  });
});
