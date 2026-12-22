import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { RawPacketDetailModal } from '../components/RawPacketDetailModal';
import type { Channel, Contact, RawPacket } from '../types';
import { packetHashFromHex } from '../utils/packetHash';
import { resetAnalyzerLookupsForTests } from '../othex/networkApi';

const lookups = vi.hoisted(() => ({ on: false }));
vi.mock('../othex/chat/meshHeard', () => ({
  getAnalyzerLookups: vi.fn(() => Promise.resolve(lookups.on)),
  analyzerSwitchHeard: () => null,
  analyzerSwitchLive: () => null,
  analyzerSwitchEpoch: () => 0,
  onAnalyzerSwitchWord: () => () => {},
  noteAnalyzerSwitchRead: () => {},
  onAnalyzerSwitch: vi.fn(() => () => {}),
}));

const nav = vi.hoisted(() => ({
  openNodePage: vi.fn(),
  shell: null as null | {
    sidebarProps: { contacts: Contact[]; onSelectConversation: ReturnType<typeof vi.fn> };
  },
}));
vi.mock('../othex/nav', () => ({
  openNodePage: nav.openNodePage,
  useOthexShellContext: () => nav.shell,
}));

vi.mock('../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
  }),
}));

const { toast } = await import('../components/ui/sonner');
const mockToast = toast as unknown as {
  success: ReturnType<typeof vi.fn>;
};

const BOT_CHANNEL: Channel = {
  key: 'eb50a1bcb3e4e5d7bf69a57c9dada211',
  name: '#bot',
  is_hashtag: true,
  on_radio: false,
  last_read_at: null,
  favorite: false,
  muted: false,
};

const BOT_PACKET: RawPacket = {
  id: 1,
  observation_id: 10,
  timestamp: 1_700_000_000,
  data: '15833fa002860ccae0eed9ca78b9ab0775d477c1f6490a398bf4edc75240',
  decrypted: false,
  payload_type: 'GroupText',
  rssi: -72,
  snr: 5.5,
  decrypted_info: null,
};

// TransportFlood ACK: header 0C (route=0 TransportFlood, type=3 ACK, ver=0),
// transport codes 3412 7856 (LE: 0x1234, 0x5678), path_len 00, ACK checksum AABBCCDD
const SCOPED_PACKET: RawPacket = {
  id: 2,
  timestamp: 1_700_000_000,
  data: '0C3412785600AABBCCDD',
  decrypted: false,
  payload_type: 'Ack',
  rssi: -80,
  snr: 3.0,
  decrypted_info: null,
};

describe('RawPacketDetailModal', () => {
  it('copies the full packet hex to the clipboard', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, {
      clipboard: { writeText },
    });

    render(<RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Copy' }));

    expect(writeText).toHaveBeenCalledWith(BOT_PACKET.data);
    expect(mockToast.success).toHaveBeenCalledWith('Packet hex copied!');
  });

  it('renders path hops as nowrap arrow-delimited groups and links hover state to the full packet hex', () => {
    render(<RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />);

    const pathDescription = screen.getByText(
      'Historical route taken (3-byte hashes added as packet floods through network)'
    );
    const pathFieldBox = pathDescription.closest('[class*="rounded-lg"]');
    expect(pathFieldBox).not.toBeNull();

    const pathField = within(pathFieldBox as HTMLElement);
    expect(pathField.getByText('3FA002 →')).toHaveClass('whitespace-nowrap');
    expect(pathField.getByText('860CCA →')).toHaveClass('whitespace-nowrap');
    expect(pathField.getByText('E0EED9')).toHaveClass('whitespace-nowrap');

    const pathRun = screen.getByText('3F A0 02 86 0C CA E0 EE D9');
    const idleClassName = pathRun.className;

    fireEvent.mouseEnter(pathFieldBox as HTMLElement);
    expect(pathRun.className).not.toBe(idleClassName);

    fireEvent.mouseLeave(pathFieldBox as HTMLElement);
    expect(pathRun.className).toBe(idleClassName);
  });

  it('shows scope card with transport codes for scoped packets without a resolved region', () => {
    render(<RawPacketDetailModal packet={SCOPED_PACKET} channels={[]} onClose={vi.fn()} />);

    expect(screen.getByText('Scope')).toBeInTheDocument();
    expect(screen.getByText('Regional')).toBeInTheDocument();
    expect(screen.getByText('0x1234, 0x5678 · unknown region')).toBeInTheDocument();
  });

  it('shows the resolved region name in the scope card when the backend matched one', () => {
    render(
      <RawPacketDetailModal
        packet={{ ...SCOPED_PACKET, region: 'nl-gr', transport_code: 0x1234 }}
        channels={[]}
        onClose={vi.fn()}
      />
    );

    expect(screen.getByText('Scope')).toBeInTheDocument();
    expect(screen.getByText('nl-gr')).toBeInTheDocument();
    // Raw codes remain visible as the secondary detail.
    expect(screen.getByText('0x1234, 0x5678')).toBeInTheDocument();
  });

  it('links the packet to the mesh analyzer only while lookups are on', async () => {
    lookups.on = true;
    resetAnalyzerLookupsForTests();
    const { unmount } = render(
      <RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />
    );
    const link = await screen.findByTestId('packet-analyzer-link');
    const hash = packetHashFromHex(BOT_PACKET.data).toLowerCase();
    expect(hash).toMatch(/^[0-9a-f]{16}$/);
    expect(link.getAttribute('href')).toMatch(new RegExp(`/#/packets/${hash}$`));
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveTextContent('Open in mesh analyzer');
    unmount();

    lookups.on = false;
    resetAnalyzerLookupsForTests();
    render(<RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />);
    await Promise.resolve();
    expect(screen.queryByTestId('packet-analyzer-link')).not.toBeInTheDocument();
  });

  it('offers View node and Open chat for a sender with a full key, closing the dialog first', () => {
    const key = 'ab'.repeat(32);
    const onSelectConversation = vi.fn();
    nav.shell = {
      sidebarProps: {
        contacts: [{ public_key: key.toUpperCase(), name: 'Acme Ridge' } as Contact],
        onSelectConversation,
      },
    };
    const onClose = vi.fn();
    const packet: RawPacket = {
      ...BOT_PACKET,
      decrypted_info: {
        channel_name: null,
        sender: 'Acme Ridge',
        channel_key: null,
        contact_key: key,
        sender_timestamp: null,
        message: null,
      },
    };
    render(<RawPacketDetailModal packet={packet} channels={[]} onClose={onClose} />);

    fireEvent.click(screen.getByRole('button', { name: 'View node' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(nav.openNodePage).toHaveBeenCalledWith(key);

    fireEvent.click(screen.getByRole('button', { name: 'Open chat' }));
    expect(onSelectConversation).toHaveBeenCalledWith({
      type: 'contact',
      id: key.toUpperCase(),
      name: 'Acme Ridge',
    });
    nav.shell = null;
  });

  it('shows no node actions for a prefix-only sender, and no Open chat for an unknown one', () => {
    const base = {
      channel_name: null,
      sender: null,
      channel_key: null,
      sender_timestamp: null,
      message: null,
    };
    const { unmount } = render(
      <RawPacketDetailModal
        packet={{ ...BOT_PACKET, decrypted_info: { ...base, contact_key: 'abcdef123456' } }}
        channels={[]}
        onClose={vi.fn()}
      />
    );
    expect(screen.queryByTestId('packet-node-actions')).not.toBeInTheDocument();
    unmount();

    render(
      <RawPacketDetailModal
        packet={{ ...BOT_PACKET, decrypted_info: { ...base, contact_key: 'cd'.repeat(32) } }}
        channels={[]}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByRole('button', { name: 'View node' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open chat' })).not.toBeInTheDocument();
  });

  it('does not show scope card for non-transport packets', () => {
    render(<RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />);

    expect(screen.queryByText('Scope')).not.toBeInTheDocument();
  });

  it('uses no bold and no divider lines (house look)', () => {
    render(<RawPacketDetailModal packet={BOT_PACKET} channels={[BOT_CHANNEL]} onClose={vi.fn()} />);
    const dialog = screen.getByRole('dialog');
    // The shared DialogTitle keeps its own class (the Othex theme caps it at 500).
    const heavy = Array.from(dialog.querySelectorAll('.font-semibold, .font-bold')).filter(
      (el) => el.tagName !== 'H2'
    );
    expect(heavy).toEqual([]);
    expect(dialog.querySelector('.border-b.border-border')).toBeNull();
  });
});
