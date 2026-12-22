import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { RawPacketList } from '../components/RawPacketList';
import type { RawPacket } from '../types';

function createPacket(overrides: Partial<RawPacket> = {}): RawPacket {
  return {
    id: 1,
    timestamp: 1700000000,
    data: '000000000000',
    payload_type: 'REQ',
    snr: null,
    rssi: null,
    decrypted: false,
    decrypted_info: null,
    ...overrides,
  };
}

describe('RawPacketList', () => {
  it('renders TF badge for transport-flood packets', () => {
    render(<RawPacketList packets={[createPacket()]} />);

    expect(screen.getByText('TF')).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('makes packet cards clickable only when an inspector handler is provided', () => {
    const packet = createPacket({ id: 9, observation_id: 22 });
    const onPacketClick = vi.fn();

    render(<RawPacketList packets={[packet]} onPacketClick={onPacketClick} />);

    fireEvent.click(screen.getByRole('button'));

    expect(onPacketClick).toHaveBeenCalledWith(packet);
  });

  it('sticks to the bottom on new packets when autoScroll is on, and holds when off', () => {
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get: () => 500,
    });
    try {
      const { container, rerender } = render(
        <RawPacketList packets={[createPacket({ id: 1 })]} autoScroll />
      );
      const list = container.querySelector('.overflow-y-auto') as HTMLElement;

      rerender(
        <RawPacketList packets={[createPacket({ id: 1 }), createPacket({ id: 2 })]} autoScroll />
      );
      expect(list.scrollTop).toBe(500);

      // Pause autoscroll, simulate the user scrolling up, then receive a packet.
      list.scrollTop = 0;
      rerender(
        <RawPacketList
          packets={[createPacket({ id: 1 }), createPacket({ id: 2 }), createPacket({ id: 3 })]}
          autoScroll={false}
        />
      );
      expect(list.scrollTop).toBe(0);
    } finally {
      delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight;
    }
  });

  it('shows type, sender, signal and time first and keeps hex for wider screens only', () => {
    render(<RawPacketList packets={[createPacket({ snr: 6.2, rssi: -71 })]} />);

    expect(screen.getByText('SNR 6.2 dB')).toBeInTheDocument();
    expect(screen.getByText('RSSI -71 dBm')).toBeInTheDocument();
    const hex = screen.getByText('000000000000');
    expect(hex.className).toContain('hidden');
    expect(hex.className).toContain('sm:block');
  });

  it('moves the summary to its own line below 480 px for three-line rows', () => {
    render(<RawPacketList packets={[createPacket({ snr: 6.2, rssi: -71 })]} />);

    const summary = screen.getByTestId('packet-row-summary');
    expect(summary.className).toContain('max-[479px]:order-first');
    expect(summary.className).toContain('max-[479px]:basis-full');
    const row = summary.parentElement as HTMLElement;
    expect(row.className).toContain('flex-wrap');
    expect(row.className).toContain('min-[480px]:flex-nowrap');
  });

  it('shows the given empty state, or "Waiting for traffic" by default', () => {
    const { rerender } = render(<RawPacketList packets={[]} />);
    expect(screen.getByText('Waiting for traffic')).toBeInTheDocument();

    rerender(<RawPacketList packets={[]} emptyState={<p>No matching packets</p>} />);
    expect(screen.getByText('No matching packets')).toBeInTheDocument();
  });

  it('mounts only a window of rows for a full buffer', () => {
    const packets = Array.from({ length: 500 }, (_, i) =>
      createPacket({ id: i + 1, observation_id: i + 1, timestamp: 1700000000 + i })
    );
    const { container } = render(<RawPacketList packets={packets} autoScroll={false} />);
    const mounted = container.querySelectorAll('[data-index]').length;
    expect(mounted).toBeGreaterThan(0);
    expect(mounted).toBeLessThan(60);
  });
});
