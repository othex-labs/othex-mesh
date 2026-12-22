import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import {
  resolveVisualizerNode,
  VisualizerNodeActions,
} from '../components/visualizer/VisualizerSheet';
import { getOthexRoute, resetOthexNavForTests } from '../othex/navStore';
import type { Contact } from '../types';

function contact(overrides: Partial<Contact> = {}): Contact {
  return {
    public_key: 'ab12cd34ef56'.padEnd(64, '0'),
    name: 'Acme Hilltop',
    type: 2,
    flags: 0,
    direct_path: null,
    direct_path_len: -1,
    direct_path_hash_mode: 0,
    last_advert: null,
    lat: 27.5,
    lon: -81.5,
    last_seen: null,
    on_radio: false,
    favorite: false,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
    ...overrides,
  };
}

afterEach(() => resetOthexNavForTests());

describe('visualizer node actions (Othex 1.2.0)', () => {
  it('resolves a 12-character graph id to the one contact behind it', () => {
    const a = contact();
    expect(resolveVisualizerNode('AB12CD34EF56', [a])).toBe(a);
  });

  it('never guesses: no match, several matches, short or ambiguous ids give nothing', () => {
    const a = contact();
    const b = contact({ public_key: 'ab12cd34ef56'.padEnd(64, '1'), name: 'Acme Ridge' });
    expect(resolveVisualizerNode('ffffffffffff', [a])).toBeNull();
    expect(resolveVisualizerNode('ab12cd34ef56', [a, b])).toBeNull();
    expect(resolveVisualizerNode('ab', [a])).toBeNull();
    expect(resolveVisualizerNode('self', [a])).toBeNull();
    expect(resolveVisualizerNode('ab12cd34ef56', [a], true)).toBeNull();
    expect(resolveVisualizerNode('ab12cd34ef56', [contact({ public_key: 'ab12cd34ef56' })])).toBe(
      null
    );
  });

  it('View node opens the node page; Show on map only with a location', () => {
    const a = contact();
    const { rerender } = render(<VisualizerNodeActions contact={a} />);
    expect(screen.getByRole('button', { name: 'Show on map' }).className).toContain('min-h-[44px]');
    fireEvent.click(screen.getByRole('button', { name: 'View node' }));
    expect(getOthexRoute()).toEqual({ page: 'node', arg: a.public_key });

    rerender(<VisualizerNodeActions contact={contact({ lat: null, lon: null })} />);
    expect(screen.queryByRole('button', { name: 'Show on map' })).toBeNull();

    rerender(<VisualizerNodeActions contact={null} />);
    expect(screen.queryByTestId('viz-node-actions')).toBeNull();
  });
});
