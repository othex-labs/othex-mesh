import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';

import { CHANNEL_SLOTS_EVENT, handleOthexChatEvent } from '../chat/chatEvents';

import type { RadioSlotMap } from '../channelRadio';
import type { OthexRadio, OthexRadiosState } from '../radioChoice';
import { ComposerFooter } from '../chat/ComposerFooter';
import {
  pickUrl,
  sendBlock,
  sendingRadioLine,
  usePickedRadio,
  type RadioPick,
  type SendCapabilityInput,
} from '../chat/sendCapability';

const CHAN = 'AB'.repeat(16);

function radio(over: Partial<OthexRadio>): OthexRadio {
  return {
    id: 1,
    label: 'Base radio',
    transport: 'tcp',
    address: '192.0.2.10',
    port: 5000,
    pubkey: null,
    name: 'Fern',
    last_seen: null,
    enabled: true,
    is_primary: true,
    online: true,
    connecting: false,
    last_error: null,
    name_matches_profile: true,
    ...over,
  };
}

function state(radios: OthexRadio[]): OthexRadiosState {
  return { profile: { name: 'Fern', updated_at: 1 }, radios, read_only: false, note: '' };
}

const TWO = state([radio({}), radio({ id: 2, label: 'Ridge radio', is_primary: false })]);

function slots(over: Partial<RadioSlotMap> = {}): RadioSlotMap {
  return {
    radio_id: 1,
    radio_label: 'Base radio',
    known: true,
    protect_radio: true,
    read_only: false,
    slots: {},
    ...over,
  };
}

function input(over: Partial<SendCapabilityInput>): SendCapabilityInput {
  return {
    serverReachable: true,
    readOnly: false,
    radioConnected: true,
    radios: TWO,
    chosen: null,
    conversationType: 'channel',
    channelKey: CHAN,
    slotMap: slots(),
    pick: null,
    ...over,
  };
}

const OFF_ALL: RadioPick = {
  radio_id: 1,
  label: 'Base radio',
  in_slot: false,
  slot: null,
  holders: [],
  detail: 'No online radio holds this channel in a slot',
};

afterEach(() => vi.unstubAllGlobals());

describe('send block with the server pick', () => {
  it('words the existing reasons in order', () => {
    expect(sendBlock(input({ serverReachable: false }))?.kind).toBe('server');
    expect(sendBlock(input({ readOnly: true }))?.kind).toBe('listen-only');
    const offline = state([radio({ online: false }), radio({ id: 2, online: false })]);
    expect(sendBlock(input({ radios: offline, radioConnected: false }))?.kind).toBe(
      'radio-offline'
    );
  });

  it('holds Send on auto when no online radio has the channel', () => {
    expect(sendBlock(input({ pick: OFF_ALL }))).toEqual({
      kind: 'channel-off-radio',
      reason: 'This channel is not on any radio. Use Put on radio in the channel info.',
    });
  });

  it('lets Send through when a radio holds it, protection is off, or the pick is unknown', () => {
    const held: RadioPick = {
      radio_id: 2,
      label: 'Ridge radio',
      in_slot: true,
      slot: 3,
      holders: [{ radio_id: 2, label: 'Ridge radio', slot: 3 }],
    };
    expect(sendBlock(input({ pick: held }))).toBeNull();
    expect(
      sendBlock(input({ pick: OFF_ALL, slotMap: slots({ protect_radio: false }) }))
    ).toBeNull();
    expect(sendBlock(input({ pick: null }))).toBeNull();
    // The main radio's own slot read wins over a stale server cache.
    expect(
      sendBlock(input({ pick: OFF_ALL, slotMap: slots({ slots: { [CHAN]: 2 } }) }))
    ).toBeNull();
    // DMs never wait on channel slots.
    expect(sendBlock(input({ pick: OFF_ALL, conversationType: 'contact' }))).toBeNull();
  });

  it('keeps the single-radio reason naming that radio', () => {
    const one = state([radio({})]);
    expect(sendBlock(input({ radios: one }))?.reason).toBe(
      'This channel is not on Base radio. Use Put on radio in the channel info.'
    );
  });
});

describe('sending radio line', () => {
  it('names the radio auto will use', () => {
    const pick: RadioPick = { radio_id: 2, label: 'Ridge radio', in_slot: true, slot: 1 };
    expect(sendingRadioLine(TWO, null, pick)?.status).toBe('Ridge radio sends · 2 of 2 ready');
    // DM answers carry only the id; the label comes from the radio list.
    expect(sendingRadioLine(TWO, null, { radio_id: 1 })?.status).toBe(
      'Base radio sends · 2 of 2 ready'
    );
    expect(sendingRadioLine(TWO, null, null)?.status).toBe('2 of 2 ready');
    expect(
      sendingRadioLine(TWO, null, { radio_id: null, detail: 'No radio is online' })?.status
    ).toBe('2 of 2 ready');
    expect(sendingRadioLine(TWO, 2, pick)?.status).toBe('ready');
  });

  it('shows it under the composer', () => {
    render(
      <ComposerFooter radios={TWO} chosen={null} pick={{ radio_id: 2, label: 'Ridge radio' }} />
    );
    expect(screen.getByTestId('composer-radio')).toHaveTextContent('Ridge radio sends');
  });
});

describe('usePickedRadio', () => {
  it('builds the pick question per conversation type', () => {
    expect(pickUrl('channel', CHAN)).toBe(`./api/othex/radios/pick?channel=${CHAN}`);
    expect(pickUrl('contact', 'cd'.repeat(32))).toBe(
      `./api/othex/radios/pick?contact=${'cd'.repeat(32)}`
    );
    expect(pickUrl('search', 'search')).toBeNull();
  });

  it('asks the server on auto with several radios', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(OFF_ALL) });
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() =>
      usePickedRadio({ type: 'channel', id: CHAN }, TWO, null, null)
    );
    await waitFor(() => expect(result.current).toEqual(OFF_ALL));
    expect(fetchMock.mock.calls[0][0]).toBe(`./api/othex/radios/pick?channel=${CHAN}`);
  });

  it('asks again when another radio (not the one shown) gains the channel', async () => {
    const onB: RadioPick = {
      radio_id: 2,
      label: 'Hill radio',
      in_slot: true,
      slot: 3,
      holders: [],
    };
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, json: () => Promise.resolve(OFF_ALL) })
      .mockResolvedValueOnce({ ok: true, json: () => Promise.resolve(onB) });
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() =>
      usePickedRadio({ type: 'channel', id: CHAN }, TWO, null, null)
    );
    await waitFor(() => expect(result.current).toEqual(OFF_ALL));
    act(() => {
      handleOthexChatEvent(CHANNEL_SLOTS_EVENT, { radio_id: 2 });
    });
    await waitFor(() => expect(result.current).toEqual(onB));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('asks nothing with one radio or a picked radio, and shrugs off a failure', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new Error('offline'));
    vi.stubGlobal('fetch', fetchMock);
    renderHook(() => usePickedRadio({ type: 'channel', id: CHAN }, state([radio({})]), null));
    renderHook(() => usePickedRadio({ type: 'channel', id: CHAN }, TWO, 2));
    expect(fetchMock).not.toHaveBeenCalled();
    const { result } = renderHook(() => usePickedRadio({ type: 'contact', id: 'cd' }, TWO, null));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(result.current).toBeNull();
  });
});
