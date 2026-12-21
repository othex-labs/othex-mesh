import { act, render, screen, waitFor } from '@testing-library/react';
import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  LAST_ONLINE_KEY,
  STALE_AFTER_MS,
  _resetCapabilitiesForTests,
  isOverdue,
  noteRadioConnected,
  noteSocketActivity,
  noteSocketClosed,
  noteSocketOpen,
  noteSocketStale,
  notePacket,
  refreshStatus,
  useCapabilities,
  useServerReachable,
} from '../capabilities';
import { SERVER_UNREACHABLE_TEXT, ShellBanners } from '../ReadOnlyBanner';

function mockStatus(body: unknown, ok = true) {
  const fetchMock = vi.fn().mockResolvedValue({ ok, json: () => Promise.resolve(body) });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('capabilities store', () => {
  beforeEach(() => {
    mockStatus({ read_only: false, protect_radio: false, queue_held: null });
    _resetCapabilitiesForTests();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    _resetCapabilitiesForTests();
  });

  it('is reachable only while the socket is open and answering', () => {
    const { result } = renderHook(() => useCapabilities());
    expect(result.current.serverReachable).toBe(false);
    act(() => noteSocketOpen());
    expect(result.current.serverReachable).toBe(true);
    act(() => noteSocketStale());
    expect(result.current.serverReachable).toBe(false);
    expect(result.current.stale).toBe(true);
    act(() => noteSocketActivity(Date.now() + 5000));
    expect(result.current.serverReachable).toBe(true);
    act(() => noteSocketClosed());
    expect(result.current.serverReachable).toBe(false);
  });

  it('flags an open socket that has gone quiet as overdue', () => {
    const t0 = Date.now();
    _resetCapabilitiesForTests({ socket: 'open', lastSeen: t0 });
    expect(isOverdue(t0 + 1000)).toBe(false);
    expect(isOverdue(t0 + STALE_AFTER_MS + 1)).toBe(true);
    noteSocketClosed();
    expect(isOverdue(t0 + STALE_AFTER_MS + 1)).toBe(false);
  });

  it('reads read-only, protected and queue-held from the status endpoint', async () => {
    const fetchMock = mockStatus({
      read_only: true,
      protect_radio: true,
      queue_held: 'Radio disconnected.',
    });
    const { result } = renderHook(() => useCapabilities());
    await waitFor(() => expect(result.current.statusLoaded).toBe(true));
    expect(fetchMock).toHaveBeenCalledWith('./api/othex/status', expect.anything());
    expect(result.current.readOnly).toBe(true);
    expect(result.current.protected).toBe(true);
    expect(result.current.queueHeld).toBe('Radio disconnected.');
  });

  it('keeps the last known state when the status call fails', async () => {
    _resetCapabilitiesForTests({ readOnly: true, statusLoaded: true });
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    await refreshStatus();
    const { result } = renderHook(() => useCapabilities());
    expect(result.current.readOnly).toBe(true);
  });

  it('refreshes the status when the radio connection changes', async () => {
    const fetchMock = mockStatus({ queue_held: null });
    noteRadioConnected(false); // first report: no refresh
    expect(fetchMock).not.toHaveBeenCalled();
    noteRadioConnected(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('remembers the last connection time for the offline screen', () => {
    localStorage.removeItem(LAST_ONLINE_KEY);
    noteSocketClosed();
    noteSocketActivity(5_000);
    expect(localStorage.getItem(LAST_ONLINE_KEY)).toBeNull(); // not while closed
    act(() => noteSocketOpen());
    const first = Number(localStorage.getItem(LAST_ONLINE_KEY));
    expect(first).toBeGreaterThan(0);
    noteSocketActivity(first + 10_000);
    expect(Number(localStorage.getItem(LAST_ONLINE_KEY))).toBe(first); // throttled
    noteSocketActivity(first + 31_000);
    expect(Number(localStorage.getItem(LAST_ONLINE_KEY))).toBe(first + 31_000);
    localStorage.removeItem(LAST_ONLINE_KEY);
  });

  it('records the last packet time', () => {
    const { result } = renderHook(() => useCapabilities());
    act(() => notePacket(123_456));
    expect(result.current.lastPacket).toBe(123_456);
  });
});

describe('useServerReachable and the server banner', () => {
  beforeEach(() => {
    mockStatus({ read_only: false });
    _resetCapabilitiesForTests();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    _resetCapabilitiesForTests();
  });

  it('ignores short blips and reports a real outage after the grace period', () => {
    vi.useFakeTimers();
    act(() => noteSocketOpen());
    const { result } = renderHook(() => useServerReachable(2000));
    expect(result.current).toBe(true);
    act(() => noteSocketClosed());
    expect(result.current).toBe(true);
    act(() => vi.advanceTimersByTime(1500));
    act(() => noteSocketOpen());
    act(() => vi.advanceTimersByTime(1000));
    expect(result.current).toBe(true);
    act(() => noteSocketClosed());
    act(() => vi.advanceTimersByTime(2100));
    expect(result.current).toBe(false);
  });

  it('shows "Server not reachable" and hides it again on reconnect', () => {
    vi.useFakeTimers();
    act(() => noteSocketOpen());
    render(<ShellBanners />);
    expect(screen.queryByText(SERVER_UNREACHABLE_TEXT)).toBeNull();
    act(() => noteSocketClosed());
    act(() => vi.advanceTimersByTime(2100));
    expect(screen.getByRole('alert')).toHaveTextContent(SERVER_UNREACHABLE_TEXT);
    act(() => noteSocketOpen());
    expect(screen.queryByText(SERVER_UNREACHABLE_TEXT)).toBeNull();
  });

  it('shows the queue-held notice with the reason', async () => {
    mockStatus({ queue_held: 'Radio disconnected.' });
    render(<ShellBanners />);
    expect(
      await screen.findByText(
        'Queued messages are still on the radio. Radio disconnected. They are read after the next connect.'
      )
    ).toBeInTheDocument();
  });
});
