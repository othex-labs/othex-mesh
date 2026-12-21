import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import { RepeaterLogin } from '../../components/RepeaterLogin';
import type { Contact } from '../../types';

function contact(over: Partial<Contact>): Contact {
  return {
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
    first_seen: null,
    last_read_at: null,
    ...over,
  };
}

const HILL = contact({ public_key: 'a1'.repeat(32), name: 'Hill Relay', type: 2 });

function renderLogin(c: Contact | null) {
  render(
    <RepeaterLogin
      repeaterName="Cedar Room"
      loading={false}
      error={null}
      password=""
      onPasswordChange={vi.fn()}
      rememberPassword={false}
      onRememberPasswordChange={vi.fn()}
      onLogin={vi.fn()}
      onLoginAsGuest={vi.fn()}
      contact={c}
      contacts={[HILL]}
      radioName="Fern base"
    />
  );
}

describe('room and repeater access layout', () => {
  it('shows last heard and the stored route as a hop chain before the login', () => {
    renderLogin(contact({ last_seen: 1_800_000_000, direct_path: 'a1', direct_path_len: 1 }));
    const summary = screen.getByTestId('access-summary');
    expect(summary).toHaveTextContent(/Last heard .+ · Route: 1 hop/);
    const route = screen.getByRole('list', { name: 'Route to Cedar Room' });
    expect(route).toHaveTextContent('Fern base');
    expect(route).toHaveTextContent('Hill Relay');
  });

  it('says flood when there is no stored route, and not heard yet', () => {
    renderLogin(contact({}));
    expect(screen.getByTestId('access-summary')).toHaveTextContent(
      'Not heard yet · No stored route: flood'
    );
    expect(screen.queryByRole('list', { name: /Route to/ })).toBeNull();
  });

  it('keeps one filled button: the password login', () => {
    renderLogin(null);
    const filled = screen
      .getAllByRole('button')
      .filter((b) => b.className.includes('--othex-button)'));
    expect(filled.map((b) => b.textContent)).toEqual(['Login with Password']);
  });
});
