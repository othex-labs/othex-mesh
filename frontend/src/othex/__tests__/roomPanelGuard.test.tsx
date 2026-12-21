import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';

import { RoomServerPanel, resetRoomCacheForTests } from '../../components/RoomServerPanel';
import type { Contact } from '../../types';

vi.mock('../ConfirmDialog', () => ({
  confirmRadioAction: vi.fn().mockResolvedValue(true),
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

function room(key: string, name: string): Contact {
  return {
    public_key: key.repeat(32),
    name,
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
}

const OPS = room('aa', 'Ops Board');
const HILL = room('bb', 'Hill Club');

function Panel({ contact }: { contact: Contact }) {
  return <RoomServerPanel key={contact.public_key} contact={contact} />;
}

function guestButton() {
  return screen.getByRole('button', { name: /guest/i });
}

describe('Othex: room panel per room', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetRoomCacheForTests();
  });

  it('a login answer after switching rooms never unlocks the room on screen', async () => {
    let answer: (v: unknown) => void = () => {};
    mockApi.roomLogin.mockImplementationOnce(() => new Promise((r) => (answer = r)));
    const { rerender } = render(<Panel contact={OPS} />);
    fireEvent.click(guestButton());
    await waitFor(() => expect(mockApi.roomLogin).toHaveBeenCalled());

    rerender(<Panel contact={HILL} />);
    await act(async () => answer({ status: 'ok', authenticated: true, message: null }));

    // Hill Club still asks for a login.
    expect(guestButton()).toBeInTheDocument();
    expect(screen.queryByText('Show Tools')).toBeNull();

    // Back in Ops Board the earlier login is there.
    rerender(<Panel contact={OPS} />);
    expect(screen.getByText('Show Tools')).toBeInTheDocument();
  });
});
