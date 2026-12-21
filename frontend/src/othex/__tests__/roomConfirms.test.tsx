import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';

import { RoomServerPanel, resetRoomCacheForTests } from '../../components/RoomServerPanel';
import type { Contact } from '../../types';

vi.mock('../ConfirmDialog', () => ({
  confirmRadioAction: vi.fn(),
  NOT_SENT_MESSAGE: 'Cancelled. Nothing was sent to the radio.',
}));

vi.mock('../../api', () => ({
  api: {
    roomLogin: vi.fn(),
    roomStatus: vi.fn(),
    roomAcl: vi.fn(),
    roomLppTelemetry: vi.fn(),
    sendRepeaterCommand: vi.fn(),
  },
}));

vi.mock('../../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), warning: vi.fn() }),
}));

const { api: rawApi } = await import('../../api');
const mockApi = rawApi as unknown as Record<string, Mock>;
const { confirmRadioAction } = await import('../ConfirmDialog');
const confirm = confirmRadioAction as unknown as Mock;

const ROOM: Contact = {
  public_key: 'cd'.repeat(32),
  name: 'Cedar Room',
  type: 3,
  flags: 0,
  direct_path: null,
  direct_path_len: -1,
  direct_path_hash_mode: 0,
  last_advert: null,
  lat: null,
  lon: null,
  last_seen: null,
  on_radio: false,
  favorite: false,
  last_contacted: null,
  last_read_at: null,
  first_seen: null,
};

function apiCalls(): number {
  return Object.values(mockApi).reduce((n, fn) => n + fn.mock.calls.length, 0);
}

describe('room requests ask first', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetRoomCacheForTests();
  });

  it('Cancel on either login sends nothing and names the room', async () => {
    confirm.mockResolvedValue(false);
    render(<RoomServerPanel contact={ROOM} />);
    fireEvent.change(screen.getByLabelText('Repeater password'), { target: { value: 'pw' } });
    fireEvent.click(screen.getByText('Login with Password'));
    fireEvent.click(screen.getByText('Login with Existing Access / Guest'));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(2));
    expect(confirm.mock.calls[0][0].title).toBe('Log in to Cedar Room?');
    expect(confirm.mock.calls[1][0].sends).toContain('without a password to Cedar Room');
    expect(apiCalls()).toBe(0);
    expect(screen.getByText('Login with Password')).toBeInTheDocument();
  });

  it('Cancel on telemetry, access list, sensors and console sends nothing', async () => {
    confirm.mockResolvedValueOnce(true);
    mockApi.roomLogin.mockResolvedValueOnce({ status: 'ok', authenticated: true, message: null });
    render(<RoomServerPanel contact={ROOM} />);
    fireEvent.click(screen.getByText('Login with Existing Access / Guest'));
    fireEvent.click(await screen.findByText('Show Tools'));
    expect(apiCalls()).toBe(1);

    confirm.mockResolvedValue(false);
    fireEvent.click(await screen.findByRole('button', { name: 'Refresh Telemetry' }));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh ACL' }));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh LPP Sensors' }));
    fireEvent.change(screen.getByLabelText('Console command'), { target: { value: 'ver' } });
    fireEvent.submit(screen.getByLabelText('Console command').closest('form')!);
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(5));
    expect(confirm.mock.calls.map((c) => c[0].title)).toEqual([
      'Log in to Cedar Room with existing access?',
      'Ask Cedar Room for its status?',
      'Ask Cedar Room for its access list?',
      'Ask Cedar Room for sensor telemetry?',
      'Send this command to Cedar Room?',
    ]);
    expect(confirm.mock.calls[4][0].detail).toBe('ver');
    await Promise.resolve();
    expect(apiCalls()).toBe(1);
  });

  it('OK sends the request', async () => {
    confirm.mockResolvedValue(true);
    mockApi.roomLogin.mockResolvedValueOnce({ status: 'ok', authenticated: true, message: null });
    mockApi.roomStatus.mockReturnValueOnce(new Promise(() => {}));
    render(<RoomServerPanel contact={ROOM} />);
    fireEvent.click(screen.getByText('Login with Existing Access / Guest'));
    fireEvent.click(await screen.findByText('Show Tools'));
    fireEvent.click(await screen.findByRole('button', { name: 'Refresh Telemetry' }));
    await waitFor(() => expect(mockApi.roomStatus).toHaveBeenCalledWith(ROOM.public_key));
  });

  it('a failed password login is not remembered', async () => {
    confirm.mockResolvedValue(true);
    mockApi.roomLogin.mockRejectedValueOnce(new Error('no answer'));
    render(<RoomServerPanel contact={ROOM} />);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.change(screen.getByLabelText('Repeater password'), { target: { value: 'pw1' } });
    fireEvent.click(screen.getByText('Login with Password'));
    await waitFor(() => expect(mockApi.roomLogin).toHaveBeenCalled());
    await screen.findByText('Show Tools');
    expect(Object.keys(localStorage).filter((k) => k.includes('server-password'))).toEqual([]);
  });
});
