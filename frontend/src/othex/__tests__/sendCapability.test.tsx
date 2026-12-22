import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';

import { CHANNEL_SLOTS_EVENT, handleOthexChatEvent, ROUTES_EVENT } from '../chat/chatEvents';

import type { RadioSlotMap } from '../channelRadio';
import {
  refreshRadios,
  refreshRadiosAfterChange,
  resetRadioChoice,
  setRadiosState,
  type OthexRadio,
  type OthexRadiosState,
} from '../radioChoice';
import { ComposerFooter } from '../chat/ComposerFooter';
import {
  pickUrl,
  sendBlock,
  sendingRadioLine,
  usePickedRadio,
  useSendBlock,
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

  it('waits for a radio that is still starting', () => {
    const start = (id: number) =>
      state(TWO.radios.map((r) => (id === 0 || r.id === id ? { ...r, ready: false } : r)));
    expect(sendBlock(input({ radios: start(2), chosen: 2 }))?.reason).toBe(
      'Ridge radio is still starting. Send waits for it.'
    );
    expect(sendingRadioLine(start(2), 2)).toMatchObject({ status: 'starting', ready: false });
    expect(sendBlock(input({ radios: start(2), chosen: 1, slotMap: null }))).toBeNull();
    expect(sendBlock(input({ radios: start(2) }))).toBeNull(); // auto takes the other one
    expect(sendingRadioLine(start(2), null)).toMatchObject({ status: '1 of 2 ready', ready: true });
    expect(sendBlock(input({ radios: start(0) }))?.reason).toMatch(/still starting/);
    expect(sendingRadioLine(start(0), null)).toMatchObject({ status: 'none ready', ready: false });
  });

  it('waits for an extra radio that is between two tries to connect', () => {
    const between = { online: false, ready: false, starting: true };
    const all = state(TWO.radios.map((r) => (r.id === 2 ? { ...r, ...between } : r)));
    expect(sendBlock(input({ radios: all, chosen: 2 }))?.reason).toMatch(/still starting/);
    expect(sendingRadioLine(all, 2)).toMatchObject({ status: 'starting', ready: false });
  });

  it('waits for a main radio that is starting (it is not online until it is done)', () => {
    const main = radio({
      online: false,
      ready: false,
      sync: { stage: 'setup', done: 0, total: null },
    });
    const off = radio({ id: 2, label: 'Ridge radio', is_primary: false, online: false });
    const why = 'Base radio is still starting. Send waits for it.';
    // one radio, on auto and with the link up or not said yet
    for (const radioConnected of [true, false])
      expect(sendBlock(input({ radios: state([main]), radioConnected }))?.reason).toBe(why);
    expect(sendBlock(input({ radios: state([main, off]), chosen: 1 }))?.reason).toBe(why);
    expect(sendBlock(input({ radios: state([main, off]) }))?.reason).toBe(why);
    expect(sendBlock(input({ radios: state([main, radio({ id: 2 })]), slotMap: null }))).toBeNull();
    // a radio that is plainly off still says so
    expect(sendBlock(input({ radios: state([radio({ online: false }), off]), chosen: 1 }))).toEqual(
      {
        kind: 'chosen-offline',
        reason: 'Base radio is offline.',
      }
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
    // A radio renamed since the pick was asked for: the list has its new name.
    expect(sendingRadioLine(TWO, null, { ...pick, label: 'Old name' })?.status).toBe(
      'Ridge radio sends · 2 of 2 ready'
    );
    // One the list does not have yet
    expect(sendingRadioLine(TWO, null, { radio_id: 9, label: 'New radio' })?.status).toBe(
      'New radio sends · 2 of 2 ready'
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

  it('asks again when another radio learns a way to the open contact, not for others', async () => {
    const key = 'cd'.repeat(32);
    const by = (radio_id: number, label: string) => ({
      ok: true,
      json: () => Promise.resolve({ ...OFF_ALL, radio_id, label }),
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(by(1, 'Base'))
      .mockResolvedValueOnce(by(2, 'Hill radio'))
      .mockResolvedValueOnce(by(1, 'Base'));
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() =>
      usePickedRadio({ type: 'contact', id: key }, TWO, null, null)
    );
    await waitFor(() => expect(result.current?.radio_id).toBe(1));
    act(() => {
      handleOthexChatEvent(ROUTES_EVENT, { public_key: 'ee'.repeat(32) });
    });
    await new Promise((r) => setTimeout(r, 450));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    act(() => {
      handleOthexChatEvent(ROUTES_EVENT, { public_key: key.toUpperCase() });
      handleOthexChatEvent(ROUTES_EVENT, { public_key: key });
    });
    await waitFor(() => expect(result.current?.radio_id).toBe(2));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    act(() => {
      handleOthexChatEvent(ROUTES_EVENT, { public_key: null });
    });
    await waitFor(() => expect(result.current?.radio_id).toBe(1));
  });

  it('asks again when a radio that was starting is ready', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(OFF_ALL) });
    vi.stubGlobal('fetch', fetchMock);
    const starting = state(TWO.radios.map((r) => (r.id === 2 ? { ...r, ready: false } : r)));
    const conversation = { type: 'channel', id: CHAN } as const;
    const { rerender } = renderHook(({ list }) => usePickedRadio(conversation, list, null, null), {
      initialProps: { list: starting },
    });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    rerender({ list: starting }); // nothing changed
    expect(fetchMock).toHaveBeenCalledTimes(1);
    rerender({ list: state(starting.radios.map((r) => ({ ...r, ready: true }))) });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
  });

  it('asks again with each new list and shows the answer it had meanwhile', async () => {
    let answer = (_r: unknown) => {};
    const by = (radio_id: number) => ({
      ok: true,
      json: () => Promise.resolve({ ...OFF_ALL, radio_id }),
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(by(1))
      .mockReturnValueOnce(new Promise((done) => (answer = done)));
    vi.stubGlobal('fetch', fetchMock);
    const conversation = { type: 'channel', id: CHAN } as const;
    const { result, rerender } = renderHook(
      ({ list }) => usePickedRadio(conversation, list, null, null),
      { initialProps: { list: TWO } }
    );
    await waitFor(() => expect(result.current?.radio_id).toBe(1));
    rerender({ list: state(TWO.radios.map((r) => ({ ...r }))) }); // half a minute later
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(result.current?.radio_id).toBe(1);
    await act(async () => answer(by(2))); // the other one hears it better by now
    await waitFor(() => expect(result.current?.radio_id).toBe(2));
  });

  it('drops an answer from before a radio came or went', async () => {
    const answer = { radio_id: 1, label: 'Base radio' };
    const ok = { ok: true, json: () => Promise.resolve(answer) };
    const fetchMock = vi.fn().mockResolvedValue(ok);
    vi.stubGlobal('fetch', fetchMock);
    const { result, rerender } = renderHook(
      ({ radios }) => usePickedRadio({ type: 'channel', id: CHAN }, radios, null),
      { initialProps: { radios: TWO } }
    );
    await waitFor(() => expect(result.current).toEqual(answer));

    for (const fails of [
      () => Promise.reject(new Error('offline')),
      () => Promise.resolve({ ok: false, json: () => Promise.resolve({}) }),
    ]) {
      const asked = fetchMock.mock.calls.length;
      fetchMock.mockImplementation(fails);
      rerender({ radios: state([radio({ online: false }), TWO.radios[1]]) });
      expect(result.current).toBeNull(); // not the radio that just went away
      await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(asked));
      rerender({ radios: { ...TWO } });
      await act(() => new Promise((done) => setTimeout(done, 20)));
      expect(result.current).toBeNull();
    }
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

describe('useSendBlock', () => {
  afterEach(() => resetRadioChoice());

  it('reads the radio list again when the main radio starts or is done', async () => {
    const starting = radio({
      online: false,
      ready: false,
      sync: { stage: 'setup', done: 0, total: null },
    });
    const answers = [state([starting]), state([radio({ ready: true })])];
    const fetchMock = vi.fn((url: string) =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve(url.endsWith('/radios') ? answers.shift() : {}),
      })
    );
    vi.stubGlobal('fetch', fetchMock);
    const asked = () => fetchMock.mock.calls.filter(([u]) => u.endsWith('/radios')).length;
    act(() => setRadiosState(state([radio({ ready: true })])));
    const dm = { type: 'contact', id: 'cd'.repeat(32), name: 'Ada' } as const;
    const { result, rerender } = renderHook(
      ({ initializing }) => useSendBlock(dm, true, null, initializing),
      { initialProps: { initializing: false } }
    );
    const before = asked();
    rerender({ initializing: true });
    await waitFor(() =>
      expect(result.current?.reason).toBe('Base radio is still starting. Send waits for it.')
    );
    rerender({ initializing: false });
    await waitFor(() => expect(result.current).toBeNull());
    expect(asked()).toBe(before + 2);
  });

  it('asks once more after a request that was already on its way', async () => {
    let first!: (v: unknown) => void;
    const answer = (r: OthexRadio) => ({ ok: true, status: 200, json: async () => state([r]) });
    const fetchMock = vi
      .fn()
      .mockReturnValueOnce(new Promise((done) => (first = done)))
      .mockResolvedValueOnce(answer(radio({ label: 'New' })));
    vi.stubGlobal('fetch', fetchMock);
    void refreshRadios();
    const again = refreshRadiosAfterChange();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    first(answer(radio({ label: 'Old' })));
    await again;
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
