import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { ContactPathDiscoveryModal } from '../components/ContactPathDiscoveryModal';
import type { Contact, PathDiscoveryResponse } from '../types';

const contact: Contact = {
  public_key: 'aa11bb22cc33' + '0'.repeat(52),
  name: 'Acme Ridge',
  type: 1,
  flags: 0,
  direct_path: null,
  direct_path_len: 0,
  direct_path_hash_mode: 0,
  last_advert: 1_700_000_000,
  lat: null,
  lon: null,
  last_seen: null,
  on_radio: false,
  favorite: false,
  last_contacted: null,
  last_read_at: null,
  first_seen: null,
};

describe('ContactPathDiscoveryModal', () => {
  it('titles the found routes without bold (Othex look)', async () => {
    const response: PathDiscoveryResponse = {
      contact,
      forward_path: { path: '4a', path_len: 1, path_hash_mode: 0 },
      return_path: { path: '', path_len: 0, path_hash_mode: 0 },
    };
    render(
      <ContactPathDiscoveryModal
        open
        onClose={vi.fn()}
        contact={contact}
        contacts={[]}
        radioName="Harbor Base"
        onDiscover={vi.fn().mockResolvedValue(response)}
      />
    );
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Find path' }));

    for (const name of ['Forward Path', 'Return Path']) {
      const heading = await within(dialog).findByRole('heading', { name });
      expect(heading.className).not.toMatch(/font-(semibold|bold)/);
    }
    expect(dialog.querySelectorAll('h4.font-semibold, h4.font-bold')).toHaveLength(0);
  });
});
