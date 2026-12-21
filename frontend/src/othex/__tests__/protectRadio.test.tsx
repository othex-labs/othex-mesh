import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const toastMock = vi.hoisted(() =>
  Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() })
);
vi.mock('../../components/ui/sonner', () => ({ toast: toastMock }));

const apiMock = vi.hoisted(() => ({
  setContactRoutingOverride: vi.fn().mockResolvedValue({ status: 'ok' }),
  bulkDeleteContacts: vi.fn().mockResolvedValue({ deleted: 1 }),
}));
vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  api: apiMock,
}));

import { ChatHeader } from '../../components/ChatHeader';
import { ContactRoutingOverrideModal } from '../../components/ContactRoutingOverrideModal';
import { BulkDeleteContactsModal } from '../../components/settings/BulkDeleteContactsModal';
import { LISTS_READ_ONLY_NOTE, PROTECTED_NOTE, radioListsLockNote } from '../networkApi';
import type {
  Channel,
  Contact,
  Conversation,
  PathDiscoveryResponse,
  RadioConfig,
} from '../../types';

const KEY = 'ab'.repeat(32);
const contact = {
  public_key: KEY,
  name: 'Alice',
  type: 1,
  flags: 0,
  direct_path: null,
  direct_path_len: -1,
  direct_path_hash_mode: -1,
  last_advert: null,
  lat: null,
  lon: null,
  last_seen: null,
  on_radio: false,
  last_contacted: null,
  last_read_at: null,
  first_seen: 1700000000,
} as unknown as Contact;
const channel = {
  key: 'CD'.repeat(16),
  name: 'Ops',
  is_hashtag: false,
  on_radio: false,
  last_read_at: null,
  flood_scope_override: null,
} as unknown as Channel;

function stubStatus(body: unknown) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(body) })
  );
}
const PROTECTED = { read_only: false, protect_radio: true, blocked_commands: [] };
const OPEN = { read_only: false, protect_radio: false, blocked_commands: [] };

function header(conversation: Conversation, extra: Record<string, unknown> = {}) {
  const props = {
    conversation,
    contacts: [contact],
    channels: [channel],
    config: null,
    notificationsSupported: false,
    notificationsEnabled: false,
    notificationsPermission: 'default' as const,
    onTrace: vi.fn(),
    onPathDiscovery: vi.fn() as unknown as (k: string) => Promise<PathDiscoveryResponse>,
    onToggleNotifications: vi.fn(),
    onToggleFavorite: vi.fn(),
    onSetChannelFloodScopeOverride: vi.fn(),
    onDeleteChannel: vi.fn(),
    onDeleteContact: vi.fn(),
    ...extra,
  };
  render(<ChatHeader {...props} />);
  // Othex: overrides and delete live in the details sheet.
  fireEvent.click(screen.getByRole('button', { name: 'Conversation details' }));
  return props;
}

afterEach(() => {
  vi.unstubAllGlobals();
  toastMock.mockClear();
  apiMock.setContactRoutingOverride.mockClear();
  apiMock.bulkDeleteContacts.mockClear();
});

describe('radioListsLockNote fails closed', () => {
  it('locks on unknown, protected, a missing flag and read-only', () => {
    expect(radioListsLockNote(null)).toBe(PROTECTED_NOTE);
    expect(radioListsLockNote({ read_only: false, protect_radio: true })).toBe(PROTECTED_NOTE);
    expect(radioListsLockNote({ read_only: false })).toBe(PROTECTED_NOTE);
    expect(radioListsLockNote({ read_only: true, protect_radio: false })).toBe(
      LISTS_READ_ONLY_NOTE
    );
    expect(radioListsLockNote({ read_only: false, protect_radio: false })).toBeNull();
  });
});

describe('ChatHeader in protected mode', () => {
  it('explains instead of deleting a contact', async () => {
    stubStatus(PROTECTED);
    const props = header({ type: 'contact', id: KEY, name: 'Alice' });
    const del = screen.getByRole('button', { name: 'Delete contact' });
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(del).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(del);
    expect(props.onDeleteContact).not.toHaveBeenCalled();
    expect(toastMock).toHaveBeenCalledWith(PROTECTED_NOTE);
  });

  it('deletes a contact once the server says the radio is not protected', async () => {
    stubStatus(OPEN);
    const props = header({ type: 'contact', id: KEY, name: 'Alice' });
    const del = screen.getByRole('button', { name: 'Delete contact' });
    await waitFor(() => expect(del).not.toHaveAttribute('aria-disabled'));
    fireEvent.click(del);
    expect(props.onDeleteContact).toHaveBeenCalledWith(KEY);
  });

  it('keeps the channel flood-scope override closed and still lets a channel be deleted', async () => {
    stubStatus(PROTECTED);
    const props = header({ type: 'channel', id: channel.key, name: 'Ops' });
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    fireEvent.click(screen.getByTitle('Set regional override'));
    expect(toastMock).toHaveBeenCalledWith(PROTECTED_NOTE);
    expect(screen.queryByRole('dialog', { name: /region/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Conversation details' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete channel' }));
    expect(props.onDeleteChannel).toHaveBeenCalledWith(channel.key);
  });

  it('keeps the channel path hop width override closed', async () => {
    stubStatus(PROTECTED);
    header(
      { type: 'channel', id: channel.key, name: 'Ops' },
      {
        config: { path_hash_mode_supported: true } as unknown as RadioConfig,
        onSetChannelPathHashModeOverride: vi.fn(),
      }
    );
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByTitle('Set path hop width override')).toHaveAttribute(
        'aria-disabled',
        'true'
      )
    );
    fireEvent.click(screen.getByTitle('Set path hop width override'));
    expect(toastMock).toHaveBeenCalledWith(PROTECTED_NOTE);
    expect(screen.queryByRole('dialog', { name: /hop width/i })).not.toBeInTheDocument();
  });
});

describe('contact list modals in protected mode', () => {
  it('routing override shows the note and sends nothing', async () => {
    stubStatus(PROTECTED);
    render(
      <ContactRoutingOverrideModal
        open
        onClose={vi.fn()}
        contact={contact}
        onSaved={vi.fn()}
        onError={vi.fn()}
      />
    );
    expect(await screen.findByText(PROTECTED_NOTE)).toBeInTheDocument();
    for (const name of ['Force Flood', 'Force Direct', 'Clear override']) {
      const btn = screen.getByRole('button', { name });
      expect(btn).toBeDisabled();
      fireEvent.click(btn);
    }
    expect(apiMock.setContactRoutingOverride).not.toHaveBeenCalled();
  });

  it('routing override works when not protected', async () => {
    stubStatus(OPEN);
    render(
      <ContactRoutingOverrideModal
        open
        onClose={vi.fn()}
        contact={contact}
        onSaved={vi.fn()}
        onError={vi.fn()}
      />
    );
    const flood = screen.getByRole('button', { name: 'Force Flood' });
    await waitFor(() => expect(flood).toBeEnabled());
    fireEvent.click(flood);
    await waitFor(() => expect(apiMock.setContactRoutingOverride).toHaveBeenCalledWith(KEY, '-1'));
  });

  it('bulk delete shows the note and cannot reach the delete step', async () => {
    stubStatus(PROTECTED);
    render(
      <BulkDeleteContactsModal open onClose={vi.fn()} contacts={[contact]} onDeleted={vi.fn()} />
    );
    expect(await screen.findByText(PROTECTED_NOTE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Select all' }));
    expect(screen.getByRole('button', { name: /Proceed to confirmation/ })).toBeDisabled();
    expect(apiMock.bulkDeleteContacts).not.toHaveBeenCalled();
  });
});
