import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import { api } from '../../api';
import { HeardBy, heardByText, invalidateHeard, resetHeardCache, type HeardRow } from '../HeardBy';
import { RadioPicker } from '../RadioPicker';
import { getOthexRoute, resetOthexNavForTests } from '../navStore';
import RadiosPage, { lastSeenText, shortKey } from '../pages/RadiosPage';
import {
  composerSenderName,
  getChosenRadio,
  othexRadioSendTarget,
  resetRadioChoice,
  setChosenRadio,
  setRadiosState,
  type OthexRadio,
  type OthexRadiosState,
} from '../radioChoice';

const KEY_A = 'a1'.repeat(32);
const KEY_B = 'b2'.repeat(32);

function radio(over: Partial<OthexRadio>): OthexRadio {
  return {
    id: 1,
    label: 'Main radio',
    transport: 'tcp',
    address: '192.0.2.10',
    port: 5000,
    pubkey: KEY_A,
    name: 'Rowan',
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

function profileState(radios: OthexRadio[]): OthexRadiosState {
  return {
    profile: { name: 'Rowan', updated_at: 1 },
    radios,
    read_only: false,
    note: 'Each radio keeps its own keys.',
  };
}

const TWO = () =>
  profileState([
    radio({}),
    radio({
      id: 2,
      label: 'Truck radio',
      is_primary: false,
      pubkey: KEY_B,
      port: 5001,
      online: false,
      name: 'Rowan truck',
      name_matches_profile: false,
    }),
  ]);

function jsonResponse(body: unknown, status = 200) {
  return { ok: status < 400, status, json: () => Promise.resolve(body) } as Response;
}

describe('radio choice and send routing', () => {
  beforeEach(() => resetRadioChoice());
  afterEach(() => vi.unstubAllGlobals());

  it('leaves single-radio sends on the core route', async () => {
    setRadiosState(profileState([radio({})]));
    expect(othexRadioSendTarget()).toBeNull();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: 1 }));
    vi.stubGlobal('fetch', fetchMock);
    await api.sendChannelMessage('00'.repeat(16), 'hello');
    expect(fetchMock.mock.calls[0][0]).toBe('./api/messages/channel');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      channel_key: '00'.repeat(16),
      text: 'hello',
    });
  });

  it('routes through the Othex send route with the picked radio', async () => {
    setRadiosState(TWO());
    expect(othexRadioSendTarget()).toEqual({ radioId: null });
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ id: 2 }));
    vi.stubGlobal('fetch', fetchMock);

    await api.sendDirectMessage(KEY_B, 'hi');
    expect(fetchMock.mock.calls[0][0]).toBe('./api/othex/radios/send/direct');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      destination: KEY_B,
      text: 'hi',
      radio_id: null,
    });

    setChosenRadio(2);
    await api.sendChannelMessage('11'.repeat(16), 'yo');
    expect(fetchMock.mock.calls[1][0]).toBe('./api/othex/radios/send/channel');
    expect(JSON.parse(fetchMock.mock.calls[1][1].body).radio_id).toBe(2);
  });

  it('resends a channel message through the radio that sent it', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ status: 'ok', message_id: 7 }));
    vi.stubGlobal('fetch', fetchMock);
    setRadiosState(profileState([radio({})]));
    await api.resendChannelMessage(7);
    // one radio online still resends through the profile (the sender may be offline)
    expect(fetchMock.mock.calls[0][0]).toBe('./api/othex/radios/send/resend/7');
    setRadiosState(TWO());
    await api.resendChannelMessage(7, true);
    expect(fetchMock.mock.calls[1][0]).toBe('./api/othex/radios/send/resend/7?new_timestamp=true');
  });

  it('budgets the composer for the radio that will send', () => {
    expect(composerSenderName(profileState([radio({})]), null, 'Rowan')).toBe('Rowan');
    expect(composerSenderName(TWO(), 1, 'Rowan')).toBe('Rowan');
    expect(composerSenderName(TWO(), 2, 'Rowan')).toBe('Rowan truck');
    // automatic: the longest name, whichever radio ends up sending
    expect(composerSenderName(TWO(), null, 'Rowan')).toBe('Rowan truck');
  });

  it('drops a pick when that radio is removed', () => {
    setRadiosState(TWO());
    setChosenRadio(2);
    setRadiosState(profileState([radio({})]));
    expect(getChosenRadio()).toBeNull();
  });
});

describe('RadioPicker', () => {
  beforeEach(() => resetRadioChoice());

  it('stays hidden with one radio', () => {
    setRadiosState(profileState([radio({})]));
    const { container } = render(<RadioPicker />);
    expect(container).toBeEmptyDOMElement();
  });

  it('defaults to the best radio and offers online radios', () => {
    setRadiosState(TWO());
    render(<RadioPicker />);
    const select = screen.getByLabelText('Send with') as HTMLSelectElement;
    expect(select.value).toBe('auto');
    expect(screen.getByRole('option', { name: 'Best radio (auto)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Main radio' })).not.toBeDisabled();
    expect(screen.getByRole('option', { name: 'Truck radio (offline)' })).toBeDisabled();
    fireEvent.change(select, { target: { value: '1' } });
    expect(getChosenRadio()).toBe(1);
    fireEvent.change(select, { target: { value: 'auto' } });
    expect(getChosenRadio()).toBeNull();
  });
});

describe('HeardBy', () => {
  beforeEach(() => {
    resetRadioChoice();
    resetHeardCache();
  });
  afterEach(() => vi.unstubAllGlobals());

  const row = (over: Partial<HeardRow>): HeardRow => ({
    radio_id: 1,
    label: 'Main radio',
    is_primary: true,
    kind: 'heard',
    path: '',
    path_len: 0,
    snr: 6,
    rssi: -90,
    heard_at: 1,
    ...over,
  });

  it('words channel, direct and sent messages', () => {
    const heard = [row({}), row({ radio_id: 2, label: 'Truck radio', path_len: 2 })];
    expect(heardByText(heard, false, false)).toBe('heard by Main radio, Truck radio');
    expect(heardByText([row({ kind: 'received', label: 'Truck radio' })], false, true)).toBe(
      'via Truck radio'
    );
    expect(
      heardByText([row({ kind: 'sent' }), row({ radio_id: 2, label: 'Truck radio' })], true, false)
    ).toBe('via Main radio');
    expect(heardByText([], false, false)).toBeNull();
  });

  it('names no receiving radio for a DM that only another radio heard', () => {
    const onlyHeard = [row({ radio_id: 2, label: 'Truck radio', kind: 'heard' })];
    expect(heardByText(onlyHeard, false, true)).toBeNull();
    expect(
      heardByText([...onlyHeard, row({ kind: 'received', label: 'Main radio' })], false, true)
    ).toBe('via Main radio');
  });

  it('batches the messages on screen into one request', async () => {
    setRadiosState(TWO());
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({
        '5': [row({}), row({ radio_id: 2, label: 'Truck radio', path_len: 1 })],
        '6': [row({ kind: 'received', radio_id: 2, label: 'Truck radio' })],
      })
    );
    vi.stubGlobal('fetch', fetchMock);
    render(
      <>
        <HeardBy messageId={5} outgoing={false} type="CHAN" />
        <HeardBy messageId={6} outgoing={false} type="PRIV" />
      </>
    );
    expect(await screen.findByText('heard by Main radio, Truck radio')).toBeInTheDocument();
    expect(screen.getByText('via Truck radio')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe('./api/othex/radios/heard?ids=5,6');
  });

  it('opens the list of radios from the heard-by text (1.2.0)', async () => {
    setRadiosState(TWO());
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        jsonResponse({
          '5': [
            row({}),
            row({ radio_id: 2, label: 'Truck radio', path_len: 2, snr: -3.5, rssi: -110 }),
            row({ radio_id: 3, label: 'Shed radio', path_len: 1, snr: null, rssi: null }),
          ],
        })
      )
    );
    render(<HeardBy messageId={5} outgoing={false} type="CHAN" />);
    const heardBy = await screen.findByRole('button', { name: 'heard by Main radio +2' });
    // A 24 px line item with a 44 px tap target (10 px ::after above and below).
    expect(heardBy.className).toContain('min-h-6');
    expect(heardBy.className).toContain('relative');
    expect(heardBy.className).toContain('after:-inset-y-2.5');
    expect(heardBy.className).toContain("after:content-['']");
    fireEvent.click(heardBy);
    const sheet = await screen.findByTestId('heard-by-sheet');
    expect(within(sheet).getByText('3 radios have this message.')).toBeInTheDocument();
    expect(within(sheet).getByText('Heard · direct · SNR 6 dB · RSSI -90 dBm')).toBeInTheDocument();
    expect(
      within(sheet).getByText('Heard · 2 hops · SNR -3.5 dB · RSSI -110 dBm')
    ).toBeInTheDocument();
    expect(within(sheet).getByText('Heard · 1 hop')).toBeInTheDocument();
  });

  it('asks nothing while the profile has one radio', async () => {
    setRadiosState(profileState([radio({})]));
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    const { container } = render(<HeardBy messageId={9} outgoing={false} type="CHAN" />);
    await new Promise((r) => setTimeout(r, 80));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });

  it('refetches a message on screen when a radio reports hearing it', async () => {
    setRadiosState(TWO());
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ '5': [row({})] }))
      .mockResolvedValueOnce(
        jsonResponse({ '5': [row({}), row({ radio_id: 2, label: 'Truck radio' })] })
      );
    vi.stubGlobal('fetch', fetchMock);
    render(<HeardBy messageId={5} outgoing={false} type="CHAN" />);
    expect(await screen.findByText('heard by Main radio')).toBeInTheDocument();
    act(() => invalidateHeard(5));
    expect(await screen.findByText('heard by Main radio, Truck radio')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    act(() => invalidateHeard(77)); // not on screen: nothing to ask
    await new Promise((r) => setTimeout(r, 80));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('ignores an older answer that arrives after a newer one', async () => {
    setRadiosState(TWO());
    let releaseOld: (r: Response) => void = () => {};
    const fetchMock = vi
      .fn()
      .mockImplementationOnce(() => new Promise<Response>((resolve) => (releaseOld = resolve)))
      .mockResolvedValueOnce(
        jsonResponse({ '5': [row({}), row({ radio_id: 2, label: 'Truck radio' })] })
      );
    vi.stubGlobal('fetch', fetchMock);
    render(<HeardBy messageId={5} outgoing={false} type="CHAN" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    act(() => invalidateHeard(5)); // a radio heard it while the first answer was on its way
    expect(await screen.findByText('heard by Main radio, Truck radio')).toBeInTheDocument();
    await act(async () => {
      releaseOld(jsonResponse({ '5': [] }));
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(screen.getByText('heard by Main radio, Truck radio')).toBeInTheDocument();
  });
});

describe('RadiosPage', () => {
  beforeEach(() => resetRadioChoice());
  afterEach(() => vi.unstubAllGlobals());

  it('formats keys and last seen', () => {
    expect(shortKey(KEY_A)).toBe('a1a1a1a1…a1a1');
    expect(shortKey(null)).toBe('Key not read yet');
    expect(lastSeenText(null)).toBe('Never seen');
    expect(lastSeenText(1000, 1030)).toBe('Seen just now');
    expect(lastSeenText(1000, 1000 + 600)).toBe('Seen 10 min ago');
  });

  it('lists radios, removes after confirming, adds a radio', async () => {
    let state = TWO();
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      if (url === './api/othex/radios' && method === 'GET') return jsonResponse(state);
      if (url === './api/othex/radios/2' && method === 'DELETE') {
        state = profileState([radio({})]);
        return jsonResponse({ removed: 2 });
      }
      if (url === './api/othex/radios' && method === 'POST') {
        return jsonResponse({ id: 3 });
      }
      return jsonResponse({ detail: 'nope' }, 404);
    });
    vi.stubGlobal('fetch', fetchMock);

    const { container } = render(<RadiosPage />);
    expect(await screen.findByText('Truck radio')).toBeInTheDocument();
    expect(screen.getByLabelText('Profile name')).toHaveValue('Rowan');
    expect(screen.getAllByText('a1a1a1a1…a1a1')).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Copy public key' })).toHaveLength(2);
    expect(screen.getByText('Each radio keeps its own keys.')).toBeInTheDocument();
    expect(screen.getByText(/Its node name is Rowan truck, not Rowan/)).toBeInTheDocument();
    expect(screen.getByText('Offline')).toBeInTheDocument();
    // the main radio has no Remove button
    expect(screen.getAllByRole('button', { name: 'Remove' })).toHaveLength(1);
    // 1.2.0: "main" is its own badge (never cut with the name); its card opens Radio controls
    expect(screen.getAllByTestId('othex-radio-main-badge')).toHaveLength(1);
    expect(screen.getByTestId('othex-radio-main-badge')).toHaveTextContent('main');
    fireEvent.click(screen.getByRole('button', { name: 'Radio controls' }));
    expect(getOthexRoute()).toEqual({ page: 'radio' });
    resetOthexNavForTests();
    expect(container.innerHTML).not.toMatch(/font-(semibold|bold|extrabold|black)/);

    fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText('Remove Truck radio?')).toBeInTheDocument();
    const dialogButtons = screen.getAllByRole('button', { name: 'Remove' });
    await act(async () => {
      fireEvent.click(dialogButtons[dialogButtons.length - 1]);
    });
    expect(
      await screen.findByText('Truck radio was removed. Its messages stay in the history.')
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      './api/othex/radios/2',
      expect.objectContaining({ method: 'DELETE' })
    );
    await waitFor(() => expect(screen.queryByText('Truck radio')).toBeNull());

    fireEvent.change(screen.getByLabelText('Name in this list'), {
      target: { value: 'Base radio' },
    });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: '192.0.2.20' } });
    fireEvent.change(screen.getByLabelText('Port'), { target: { value: '5002' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Add radio' }));
    });
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({
      label: 'Base radio',
      transport: 'tcp',
      address: '192.0.2.20',
      port: 5002,
    });
    expect(await screen.findByText('Added. It connects in the background.')).toBeInTheDocument();
  });

  it('shows the server reason when adding fails', async () => {
    const fetchMock = vi.fn(async (...args: [string, RequestInit?]) => {
      if (args[1]?.method === 'POST')
        return jsonResponse({ detail: 'That radio is already in the list as Main radio' }, 409);
      return jsonResponse(TWO());
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<RadiosPage />);
    await screen.findByText('Truck radio');
    fireEvent.change(screen.getByLabelText('Name in this list'), { target: { value: 'Copy' } });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: '192.0.2.10' } });
    fireEvent.change(screen.getByLabelText('Port'), { target: { value: '5000' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Add radio' }));
    });
    expect(
      await screen.findByText('That radio is already in the list as Main radio')
    ).toBeInTheDocument();
  });
});
