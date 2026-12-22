import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import { NeighborPopup } from '../components/NeighborsMiniMap';

const RIDGE = 'ab'.repeat(32);

describe('NeighborPopup', () => {
  it('offers Open node and Show on map for an identified neighbor', () => {
    const open = vi.fn();
    const show = vi.fn();
    render(
      <NeighborPopup
        neighbor={{
          lat: 1,
          lon: 2,
          name: 'Ridge Relay',
          pubkey_prefix: RIDGE.slice(0, 12),
          snr: 4,
          public_key: RIDGE,
        }}
        onOpenNode={open}
        onShowOnMap={show}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Open node' }));
    fireEvent.click(screen.getByRole('button', { name: 'Show on map' }));
    expect(open).toHaveBeenCalledWith(RIDGE);
    expect(show).toHaveBeenCalledWith(RIDGE);
  });

  it('stays a plain label without a full key or handlers', () => {
    const { rerender } = render(
      <NeighborPopup
        neighbor={{ lat: 1, lon: 2, name: null, pubkey_prefix: 'abcdef', snr: 4 }}
        onOpenNode={vi.fn()}
      />
    );
    expect(screen.getByText('abcdef')).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
    rerender(
      <NeighborPopup
        neighbor={{ lat: 1, lon: 2, name: 'Fern', pubkey_prefix: 'ab', snr: 4, public_key: RIDGE }}
      />
    );
    expect(screen.queryByRole('button')).toBeNull();
  });
});
