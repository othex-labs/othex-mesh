import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import { BackupSection } from '../radio/BackupSection';

const DEVICE = 'ab'.repeat(32);
// the fake radio's key only, never a real one
const FAKE_KEY = 'fa'.repeat(64);

const BACKUP = {
  format: 'othex-radio-backup',
  version: 1,
  exported_at: '2026-12-20T00:00:00Z',
  device: { name: 'Acme Ridge', public_key: DEVICE },
  share: null,
  channel_keys: false,
  channel_slots: [],
  contacts: [],
};

type Pending = { resolve: (v: unknown) => void };

function stub() {
  const reveals: Pending[] = [];
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    if (url.endsWith('/private-key/reveal')) {
      return new Promise((resolve) => {
        reveals.push({
          resolve: (body) => resolve({ ok: true, status: 200, json: () => Promise.resolve(body) }),
        });
      });
    }
    void init;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(BACKUP) });
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, reveals };
}

const revealCalls = (fetchMock: ReturnType<typeof stub>['fetchMock']) =>
  fetchMock.mock.calls.filter(([u]) => String(u).endsWith('/private-key/reveal'));

describe('BackupSection private key', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('asks once per reveal, binds it to the shown radio and never shows a late answer after Hide', async () => {
    const { fetchMock, reveals } = stub();
    const confirm = vi.fn().mockResolvedValue(true);
    render(<BackupSection radioName="Acme Ridge" confirm={confirm} device={DEVICE} />);
    await screen.findByTestId('othex-radio-backup');

    fireEvent.click(screen.getByRole('button', { name: 'Show private key' }));
    await waitFor(() => expect(revealCalls(fetchMock)).toHaveLength(1));
    // a second press while the first is out does nothing
    const busy = screen.getByRole('button', { name: 'Reading...' });
    expect(busy).toBeDisabled();
    fireEvent.click(busy);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(revealCalls(fetchMock)[0][1]?.body))).toEqual({
      confirm: true,
      device: DEVICE,
    });

    await act(async () => reveals[0].resolve({ private_key: FAKE_KEY, reveal_secs: 30 }));
    expect(await screen.findByTestId('othex-private-key')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Hide now' }));
    expect(screen.queryByTestId('othex-private-key')).not.toBeInTheDocument();
    expect(revealCalls(fetchMock)).toHaveLength(1);
  });

  it('drops an answer that arrives after the section closed', async () => {
    const { fetchMock, reveals } = stub();
    const confirm = vi.fn().mockResolvedValue(true);
    const view = render(<BackupSection radioName="Acme Ridge" confirm={confirm} device={DEVICE} />);
    await screen.findByTestId('othex-radio-backup');
    fireEvent.click(screen.getByRole('button', { name: 'Show private key' }));
    await waitFor(() => expect(revealCalls(fetchMock)).toHaveLength(1));
    view.unmount();
    await act(async () => reveals[0].resolve({ private_key: FAKE_KEY, reveal_secs: 30 }));
    expect(screen.queryByText(FAKE_KEY)).not.toBeInTheDocument();
  });

  it('asks nothing and reads nothing when the radio gave no identity', async () => {
    const { fetchMock } = stub();
    const confirm = vi.fn().mockResolvedValue(true);
    render(<BackupSection radioName="Acme Ridge" confirm={confirm} device={null} />);
    await screen.findByTestId('othex-radio-backup');
    fireEvent.click(screen.getByRole('button', { name: 'Show private key' }));
    expect(await screen.findByText(/did not say which radio/)).toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
    expect(revealCalls(fetchMock)).toHaveLength(0);
  });

  it('reads nothing when the reveal confirm is cancelled', async () => {
    const { fetchMock } = stub();
    const confirm = vi.fn().mockResolvedValue(false);
    render(<BackupSection radioName="Acme Ridge" confirm={confirm} device={DEVICE} />);
    await screen.findByTestId('othex-radio-backup');
    const before = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Show private key' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    expect(fetchMock.mock.calls.length).toBe(before);
  });
});
