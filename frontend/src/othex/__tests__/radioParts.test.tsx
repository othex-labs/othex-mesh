import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import type { Contact } from '../../types';
import { loginOutcomeFrom } from '../../hooks/useRepeaterDashboard';
import { encodeQr } from '../qr';
import { radioCardFacts, radioCardState, type CardRadio } from '../radio/RadioCard';
import { getOthexRoute, resetOthexNavForTests } from '../navStore';
import { RadioSummaryCard } from '../radio/RadioSummaryCard';
import {
  autoAddChanges,
  autoAddDraft,
  autoAddSummary,
  changedOnly,
  describeAutoAddDiff,
  describeConfigDiff,
  maxHopsChips,
  maxHopsLabel,
  plainRadioError,
  privateKeyHelp,
  txPowerChips,
  txPowerError,
} from '../radio/radioFacts';
import { hopsText, routeChain } from '../radio/repeaterRoute';
import { repeaterRows, RepeaterTools } from '../radio/RepeaterTools';
import { slotCells, slotSummary } from '../radio/SlotMap';
import { snrLevel } from '../radio/SnrBars';
import { formFrom, mergeRadioConfig } from '../radio/useRadioForm';

const KEY = (c: string) => c.repeat(64);

function contact(over: Partial<Contact>): Contact {
  return {
    public_key: KEY('a'),
    name: 'Acme Hilltop',
    type: 2,
    flags: 0,
    direct_path: null,
    direct_path_len: -1,
    direct_path_hash_mode: -1,
    last_advert: null,
    lat: null,
    lon: null,
    last_seen: 1000,
    on_radio: false,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
    ...over,
  } as Contact;
}

describe('slot map', () => {
  const map = {
    known: true,
    slots: { [KEY('1')]: 0, [KEY('2')]: 1, [KEY('3')]: 3 },
    radio_label: 'Acme Ridge',
    protect_radio: true,
    read_only: false,
    device: null,
    slot_count: 6,
    empty: [2, 4],
    unknown: [5],
    complete: false,
  } as never;

  it('lays out used, empty and unread slots with where each channel lives', () => {
    const cells = slotCells(
      map,
      [{ key: KEY('1'), name: 'Public', is_hashtag: false }],
      [{ key: KEY('2'), name: '#acme-hikers' }]
    );
    expect(cells.map((c) => c.state)).toEqual([
      'used',
      'used',
      'empty',
      'used',
      'empty',
      'unknown',
    ]);
    expect(cells[0]).toMatchObject({ where: 'app', name: 'Public' });
    expect(cells[1]).toMatchObject({ where: 'dismissed', name: '#acme-hikers' });
    expect(cells[3]).toMatchObject({ where: 'radio-only', name: null });
  });

  it('shows a second slot holding the same key as used, never as empty', () => {
    const cells = slotCells(
      { ...(map as object), empty: [4], others: { '2': KEY('1') } } as never,
      [{ key: KEY('1'), name: 'Public', is_hashtag: false }],
      []
    );
    expect(cells[2]).toMatchObject({ state: 'used', where: 'app', name: 'Public' });
  });

  it('summarizes the closed section', () => {
    expect(slotSummary(map)).toBe('3 of 6 used · 2 empty · 1 not read');
    expect(slotSummary(null)).toBe('Reading...');
  });
});

describe('radio facts', () => {
  it('writes the confirm diff as before → after', () => {
    const current = {
      name: 'Acme Ridge',
      tx_power: 17,
      lat: 1,
      lon: 2,
      radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 },
    } as never;
    expect(describeConfigDiff({ tx_power: 22 }, current)).toBe('TX power 17 → 22 dBm');
    expect(describeConfigDiff({ tx_power: 17 }, current)).toBe('No changes.');
  });

  it('writes each coordinate on its own', () => {
    const current = { lat: 38, lon: -97 } as never;
    expect(changedOnly({ lat: 39, lon: -97 }, current)).toEqual({ lat: 39 });
    expect(changedOnly({ lat: 38, lon: -98 }, current)).toEqual({ lon: -98 });
    expect(changedOnly({ lat: 38, lon: -97 }, current)).toEqual({});
  });

  it('keeps unsaved edits in other groups when the radio config changes', () => {
    const cfg = {
      name: 'Acme Ridge',
      lat: 38,
      lon: -97,
      tx_power: 17,
      radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 },
    } as never;
    const base = formFrom(cfg, null);
    const draft = { ...base, name: 'Acme Hill', lat: '38.1234567' };
    const next = formFrom({ ...(cfg as object), lat: 38.123457, tx_power: 20 } as never, null);
    const merged = mergeRadioConfig(draft, base, next, new Set(['lat', 'lon', 'advertLocation']));
    expect(merged.name).toBe('Acme Hill'); // unsaved, kept
    expect(merged.lat).toBe('38.123457'); // just saved: what the radio holds
    expect(merged.txPower).toBe('20'); // untouched: the new value
  });

  it('caps TX power and offers chips up to the limit', () => {
    expect(txPowerError('30', 22)).toMatch(/22/);
    expect(txPowerError('20', 22)).toBeNull();
    expect(txPowerError('0', 22)).toBeNull();
    expect(txPowerError('-1', 22)).toBe('Enter 0 dBm or more.');
    const chips = txPowerChips(22);
    expect(Math.max(...chips)).toBe(22);
  });

  it('only offers the key write once the whole key is typed', () => {
    expect(privateKeyHelp('ab'.repeat(10)).ready).toBe(false);
    expect(privateKeyHelp('ab'.repeat(64)).ready).toBe(true);
    expect(privateKeyHelp('zz'.repeat(64)).ready).toBe(false);
  });
});

describe('plain radio errors', () => {
  it('drops raw firmware codes and says what happened', () => {
    expect(
      plainRadioError(
        "Failed to send trace: {'error_code': 1, 'code_string': 'ERR_CODE_UNSUPPORTED_CMD'}"
      )
    ).toBe('Failed to send trace: this radio does not support that command.');
    expect(
      plainRadioError(
        "The login request could not be sent to the repeater. You're free to attempt interaction; try logging in again if authenticated actions fail. ({'error_code': 2})"
      )
    ).toBe('The login request could not be sent to the repeater.');
    expect(plainRadioError('No answer')).toBe('No answer');
  });
});

describe('summary card', () => {
  it('shows link, battery, slots and contacts from the server summary', () => {
    render(
      <RadioSummaryCard
        config={{ name: 'Acme Ridge', radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 } } as never}
        health={{ radio_connected: true, radio_state: 'connected' } as never}
        summary={
          {
            battery_mv: 4010,
            slots: { used: 12, total: 40 },
            contacts: { used: 150, max: 350 },
            clock: { drift_secs: 2 },
            connection: { connected: true, paused: false },
            last_advert_time: null,
          } as never
        }
        radioName="Acme Ridge"
      />
    );
    const card = screen.getByTestId('othex-radio-summary');
    expect(within(card).getByText(/12 of 40/)).toBeInTheDocument();
    expect(within(card).getByText(/150 of 350/)).toBeInTheDocument();
    expect(within(card).getByText(/4\.01 V/)).toBeInTheDocument();
  });

  it('wraps a long name instead of cutting it, and opens Network (1.2.0)', () => {
    render(
      <RadioSummaryCard
        config={null}
        health={{ radio_connected: true, radio_state: 'connected' } as never}
        summary={null}
        radioName="Acme Ridge Hilltop Relay With A Very Long Name"
      />
    );
    const name = screen.getByText('Acme Ridge Hilltop Relay With A Very Long Name');
    expect(name.className).toContain('line-clamp-2');
    expect(name.className).not.toContain('truncate');
    fireEvent.click(screen.getByRole('button', { name: 'Network' }));
    expect(getOthexRoute()).toEqual({ page: 'network' });
    resetOthexNavForTests();
  });
});

describe('signal and routes', () => {
  it('turns SNR into bars', () => {
    expect(snrLevel(8).bars).toBe(4);
    expect(snrLevel(-3).bars).toBe(2);
    expect(snrLevel(-18).bars).toBe(0);
    expect(snrLevel(null)).toEqual({ bars: 0, tone: 'off' });
  });

  it('resolves route hops against known repeaters, marking unknown and shared prefixes', () => {
    const contacts = [
      contact({ public_key: 'aa' + KEY('1').slice(2), name: 'Acme North' }),
      contact({ public_key: 'bb' + KEY('2').slice(2), name: 'Acme East' }),
      contact({ public_key: 'bb' + KEY('3').slice(2), name: 'Acme West' }),
    ];
    const chain = routeChain(
      { path: 'aabbcc', path_len: 3 },
      { name: 'Acme Ridge', publicKey: null },
      { name: 'Acme Hilltop', publicKey: KEY('9') },
      contacts
    );
    expect(chain.map((n) => n.name)).toEqual([
      'Acme Ridge',
      'Acme North',
      '2 repeaters match',
      'Unknown repeater',
      'Acme Hilltop',
    ]);
    expect(chain[2].ambiguous).toBe(true);
    expect(chain[3].unknown).toBe(true);
    expect(hopsText(-1)).toBe('flood');
    expect(hopsText(0)).toBe('direct');
    expect(hopsText(2)).toBe('2 hops');
  });

  it('merges heard repeaters with contacts, newest first', () => {
    const rows = repeaterRows(
      [contact({ public_key: KEY('a'), last_seen: 100 })],
      [
        {
          public_key: KEY('a'),
          name: 'Acme Hilltop',
          type: 2,
          lat: null,
          lon: null,
          last_heard: 500,
          first_seen: null,
          last_advert: null,
          hops: 1,
          adverts_heard: 3,
          snr: 6.5,
        },
        {
          public_key: KEY('b'),
          name: 'Acme Bay',
          type: 2,
          lat: null,
          lon: null,
          last_heard: 300,
          first_seen: null,
          last_advert: null,
          hops: 0,
          adverts_heard: 1,
          snr: -4,
        },
        {
          public_key: KEY('c'),
          name: 'Acme Pocket',
          type: 1,
          lat: null,
          lon: null,
          last_heard: 900,
          first_seen: null,
          last_advert: null,
          hops: 0,
          adverts_heard: 1,
          snr: 1,
        },
      ]
    );
    expect(rows.map((r) => r.name)).toEqual(['Acme Hilltop', 'Acme Bay']);
    expect(rows[0]).toMatchObject({ snr: 6.5, hops: 1, lastHeard: 500 });
  });
});

describe('repeater login', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('gives a structured outcome', () => {
    expect(loginOutcomeFrom({ status: 'ok', authenticated: true, message: null })).toEqual({
      ok: true,
      status: 'authenticated',
      message: null,
    });
    expect(
      loginOutcomeFrom({ status: 'timeout', authenticated: false, message: null })
    ).toMatchObject({
      ok: false,
      status: 'not_confirmed',
    });
  });

  it('stops after a failed login: commands stay off and nothing else is sent', async () => {
    const { api } = await import('../../api');
    const login = vi
      .spyOn(api, 'repeaterLogin')
      .mockResolvedValue({ status: 'timeout', authenticated: false, message: 'No answer' });
    const command = vi.spyOn(api, 'sendRepeaterCommand');
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }))
    );
    const confirm = vi.fn().mockResolvedValue(true);
    render(
      <RepeaterTools
        contacts={[contact({ public_key: KEY('a'), name: 'Acme Hilltop' })]}
        confirm={confirm}
        disabled={false}
        me={{ name: 'Acme Ridge', publicKey: KEY('f') }}
      />
    );
    fireEvent.click(screen.getByTestId('othex-repeater-row'));
    fireEvent.click(screen.getByRole('button', { name: /Log in/ }));
    expect(await screen.findByTestId('othex-repeater-login-failed')).toHaveTextContent('No answer');
    expect(login).toHaveBeenCalledTimes(1);
    expect(confirm).toHaveBeenCalledWith(
      expect.objectContaining({ title: 'Log in to Acme Hilltop?' })
    );
    expect(screen.getByRole('button', { name: 'Firmware version' })).toBeDisabled();
    expect(command).not.toHaveBeenCalled();
  });

  it('offers View node for a full key and opens the node page', () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }))
    );
    render(
      <RepeaterTools
        contacts={[contact({ public_key: KEY('a'), name: 'Acme Hilltop' })]}
        confirm={vi.fn()}
        disabled={false}
        me={{ name: 'Acme Ridge', publicKey: null }}
      />
    );
    fireEvent.click(screen.getByTestId('othex-repeater-row'));
    fireEvent.click(screen.getByRole('button', { name: 'View node' }));
    expect(getOthexRoute()).toEqual({ page: 'node', arg: KEY('a') });
    resetOthexNavForTests();
  });

  it('sends nothing when the login confirm is declined', async () => {
    const { api } = await import('../../api');
    const login = vi.spyOn(api, 'repeaterLogin');
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }))
    );
    render(
      <RepeaterTools
        contacts={[contact({ public_key: KEY('a') })]}
        confirm={vi.fn().mockResolvedValue(false)}
        disabled={false}
        me={{ name: 'Acme Ridge', publicKey: null }}
      />
    );
    fireEvent.click(screen.getByTestId('othex-repeater-row'));
    fireEvent.click(screen.getByRole('button', { name: /Log in/ }));
    await waitFor(() => expect(screen.queryByText('Logging in...')).not.toBeInTheDocument());
    expect(login).not.toHaveBeenCalled();
  });
});

describe('repeater trace', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('says the trace is direct and never shows the stored route as the path it took', async () => {
    const { api } = await import('../../api');
    const trace = vi
      .spyOn(api, 'requestTrace')
      .mockResolvedValue({ remote_snr: 6.5, local_snr: 4.25, path_len: 1 });
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }))
    );
    const hop = contact({ public_key: KEY('b'), name: 'Acme Midway', last_seen: 500 });
    const confirm = vi.fn().mockResolvedValue(true);
    render(
      <RepeaterTools
        contacts={[
          contact({
            public_key: KEY('a'),
            name: 'Acme Hilltop',
            direct_path: KEY('b').slice(0, 2),
            direct_path_len: 1,
          }),
          hop,
        ]}
        confirm={confirm}
        disabled={false}
        me={{ name: 'Acme Ridge', publicKey: KEY('f') }}
      />
    );
    fireEvent.click(screen.getAllByTestId('othex-repeater-row')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Trace' }));
    await waitFor(() => expect(trace).toHaveBeenCalledTimes(1));
    expect(confirm.mock.calls[0][0].sends).toMatch(/direct trace/);
    expect(confirm.mock.calls[0][0].sends).not.toMatch(/route/);
    const result = await screen.findByText(/heard us at 6.5 dB/);
    expect(result).toHaveTextContent('Direct, no repeaters in between.');
    const chain = screen.getByRole('list', { name: /Direct trace/ });
    expect(within(chain).queryByText('Acme Midway')).not.toBeInTheDocument();
    expect(within(chain).getByText('Acme Hilltop')).toBeInTheDocument();
  });

  it('sends nothing when the trace confirm is declined', async () => {
    const { api } = await import('../../api');
    const trace = vi.spyOn(api, 'requestTrace');
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) }))
    );
    const confirm = vi.fn().mockResolvedValue(false);
    render(
      <RepeaterTools
        contacts={[contact({ public_key: KEY('a') })]}
        confirm={confirm}
        disabled={false}
        me={{ name: 'Acme Ridge', publicKey: null }}
      />
    );
    fireEvent.click(screen.getByTestId('othex-repeater-row'));
    fireEvent.click(screen.getByRole('button', { name: 'Trace' }));
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    expect(trace).not.toHaveBeenCalled();
  });
});

describe('my radios card', () => {
  const base = {
    id: 1,
    label: 'Rooftop',
    transport: 'tcp',
    address: '10.0.0.5',
    port: 5000,
    pubkey: null,
    name: null,
    last_seen: 1000,
    enabled: true,
    is_primary: true,
    online: true,
    connecting: false,
    last_error: null,
    name_matches_profile: null,
  } as CardRadio;

  it('says link up with the last packet age', () => {
    expect(radioCardState({ ...base, ready: true, last_packet: 1000 }, 1000 + 9 * 60).text).toBe(
      'Link up · last packet 9 min ago'
    );
  });

  it('never shows the connect time as the last packet', () => {
    // last_seen is the connect time here; no packet has been heard yet
    expect(radioCardState({ ...base, ready: true, last_packet: null }, 1000 + 9 * 60).text).toBe(
      'Link up · no packets yet'
    );
  });

  it('shows start-up progress', () => {
    expect(
      radioCardState({ ...base, ready: false, sync: { stage: 'slots', done: 12, total: 40 } }).text
    ).toBe('Starting (reading slots 12/40)');
    // the main radio is not online until its set-up is done
    const sync = { stage: 'setup', done: 0, total: null };
    expect(radioCardState({ ...base, online: false, ready: false, sync }).text).toMatch(
      /^Starting/
    );
    expect(radioCardState({ ...base, online: false, ready: false, sync: null }).text).not.toMatch(
      /^Starting/
    );
  });

  it('lists only the facts it knows', () => {
    const facts = radioCardFacts({
      ...base,
      battery_mv: 4010,
      firmware: 'v1.9',
      slots_used: 12,
      slots_total: 40,
      contacts_used: null,
      contacts_max: null,
    });
    expect(facts.map((f) => f.label)).toEqual(['Battery', 'Firmware', 'Channel slots']);
  });
});

describe('qr', () => {
  it('builds a square code that grows with the text', () => {
    const small = encodeQr('meshcore://acme');
    expect(small.size).toBe(small.version * 4 + 17);
    expect(small.modules).toHaveLength(small.size);
    const big = encodeQr(`meshcore://${'ab'.repeat(120)}`);
    expect(big.version).toBeGreaterThan(small.version);
    // finder pattern corners are dark
    expect(small.modules[0][0]).toBe(true);
    expect(small.modules[0][small.size - 1]).toBe(true);
  });
});

describe('auto-add helpers', () => {
  const READ = {
    config: 0x85,
    overwrite_oldest: true,
    types: { chat: false, repeater: true, room: false, sensor: false },
    max_hops: 4,
    adds_every_type: false,
    device: 'ab'.repeat(32),
    read_at: 1000,
    protect_radio: true,
    read_only: false,
    server_sets_overwrite: false,
  };

  it('names the distance limit the way the radio counts it', () => {
    expect(maxHopsLabel(0)).toBe('Any distance');
    expect(maxHopsLabel(1)).toBe('Direct only');
    expect(maxHopsLabel(2)).toBe('Up to 1 hop');
    expect(maxHopsLabel(4)).toBe('Up to 3 hops');
    expect(maxHopsLabel(64)).toBe('Up to 63 hops');
    expect(maxHopsChips(0).map((c) => c.value)).toEqual([0, 1, 2, 3, 4, 6, 9]);
    // 1.2.0: short chip words under the "Maximum hops" heading (stored n = n-1 hops)
    expect(maxHopsChips(0).map((c) => c.label)).toEqual([
      'Any',
      'Direct',
      '1 hop',
      '2 hops',
      '3 hops',
      '5 hops',
      '8 hops',
    ]);
    // the radio's own value is kept as a choice
    expect(maxHopsChips(5).map((c) => c.value)).toEqual([0, 1, 2, 3, 4, 5, 6, 9]);
    expect(maxHopsChips(null)).toHaveLength(7);
  });

  it('sends only what changed', () => {
    const d = autoAddDraft(READ);
    expect(autoAddChanges(READ, d)).toEqual({});
    expect(describeAutoAddDiff(READ, d)).toBe('');
    const next = {
      ...d,
      every: true,
      types: { ...d.types, repeater: false, room: true },
      maxHops: 1,
    };
    expect(autoAddChanges(READ, next)).toEqual({
      adds_every_type: true,
      types: { repeater: false, room: true },
      max_hops: 1,
    });
    expect(describeAutoAddDiff(READ, next).split('\n')).toEqual([
      'Add every type off → on',
      'Repeaters on → off',
      'Room servers off → on',
      'Maximum hops 3 hops → Direct',
    ]);
    // a value the radio does not report is never sent
    const unknown = { ...READ, max_hops: null, adds_every_type: null };
    expect(autoAddChanges(unknown, autoAddDraft(unknown))).toEqual({});
  });

  it('sums the settings up for the closed section', () => {
    expect(autoAddSummary(null)).toBe('What the radio does with nodes it hears for the first time');
    expect(autoAddSummary(READ)).toBe('Repeaters · overwrites oldest when full · up to 3 hops');
    expect(
      autoAddSummary({ ...READ, adds_every_type: true, overwrite_oldest: false, max_hops: 0 })
    ).toBe('Every type · stops when full');
    expect(
      autoAddSummary({ ...READ, types: { chat: true, repeater: false, room: true, sensor: false } })
    ).toBe('Companions, room servers · overwrites oldest when full · up to 3 hops');
  });
});
