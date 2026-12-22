import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const h = vi.hoisted(() => ({ shell: null as unknown }));

vi.mock('../nav', async (original) => ({
  ...(await original<typeof import('../nav')>()),
  useOthexShellContext: () => h.shell,
  navigateOthex: vi.fn(),
}));

import { MenuStatusStrip, StatusBar } from '../../components/StatusBar';
import type { HealthStatus } from '../../types';
import { pushBackLayer } from '../backClose';
import { getOthexRoute, openOthexPage, resetOthexNavForTests } from '../navStore';
import RadioPage from '../pages/RadioPage';
import RadiosPage from '../pages/RadiosPage';
import type { CardRadio } from '../radio/RadioCard';
import {
  getChosenRadio,
  refreshRadios,
  reloadRadioPick,
  resetRadioChoice,
  saveDefaultRadio,
  setChosenRadio,
  setRadiosState,
  type OthexRadiosState,
} from '../radioChoice';
import { canPickRadio, headerRadioState, radioOptionLabel } from '../RadioSwitcher';
import { radioApi } from '../radio/radioApi';
import { RadioSettingsCard } from '../settings/RadioSettingsCard';

const SETUP = { stage: 'setup', done: 0, total: null };
const KEY = (n: number) => n.toString(16).padStart(2, '0').repeat(32);

function radio(id: number, label: string, over: Partial<CardRadio> = {}): CardRadio {
  return {
    id,
    label,
    transport: 'tcp',
    address: '192.0.2.10',
    port: 5000 + id,
    pubkey: KEY(id),
    name: `Acme ${label}`,
    last_seen: null,
    enabled: true,
    is_primary: id === 1,
    online: true,
    ready: true,
    connecting: false,
    last_error: null,
    name_matches_profile: true,
    battery_mv: 4000,
    ...over,
  };
}

function listOf(radios: CardRadio[], def: number | null = null): OthexRadiosState {
  return {
    profile: { name: 'Acme', updated_at: 1 },
    radios,
    read_only: false,
    note: 'Each radio keeps its own keys.',
    default_radio_id: def,
  };
}

const NODES = (n: number) => Array.from({ length: n }, (_, i) => radio(i + 1, `node${i + 1}`));

const CONFIG = {
  name: 'Acme node1',
  public_key: KEY(1),
  lat: 38.6,
  lon: -97.5,
  tx_power: 17,
  max_tx_power: 22,
  radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 },
  path_hash_mode: 0,
  path_hash_mode_supported: true,
  advert_location_source: 'current',
  multi_acks_enabled: false,
  telemetry_mode_base: 0,
  telemetry_mode_loc: 0,
  telemetry_mode_env: 0,
};
const CONFIG_2 = { ...CONFIG, name: 'Acme node2', public_key: KEY(2), tx_power: 9 };

const AS = (n: number) => ({ name: `Acme node${n}`, public_key: KEY(n) });

const HEALTH: HealthStatus = {
  status: 'ok',
  radio_connected: true,
  radio_initializing: false,
  connection_info: 'TCP 192.0.2.10',
  database_size_mb: 1.2,
  oldest_undecrypted_timestamp: null,
  fanout_statuses: {},
  bots_disabled: false,
};

let list: OthexRadiosState;
let calls: Array<{ method: string; url: string; body: unknown }>;
let configStatus = 200;
let readStatus = 200;
let answering = 2;
let unnamed = false;

function stubServer() {
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (method !== 'GET') calls.push({ method, url, body });
      let status = 200;
      let answer: unknown = {};
      if (url.includes('/othex/status')) answer = { read_only: false, protect_radio: true };
      else if (url.includes('/radio/summary')) {
        status = 503;
        answer = { detail: 'not in this test' };
      } else if (url.endsWith('/radios/2/config')) {
        status = method === 'PATCH' ? configStatus : readStatus;
        answer =
          status === 200
            ? {
                ...CONFIG_2,
                ...AS(answering),
                ...(unnamed ? { name: '' } : {}),
                ...(method === 'PATCH' ? (body as { update: object }).update : {}),
              }
            : { detail: 'The radio did not confirm the change' };
      } else if (method === 'PATCH' && url.endsWith('/radios/default'))
        list = { ...list, default_radio_id: (body as { radio_id: number | null }).radio_id };
      else if (method === 'PATCH' && url.endsWith('/othex/radios/2'))
        list = {
          ...list,
          radios: list.radios.map((r) =>
            r.id === 2 ? { ...r, label: (body as { label: string }).label } : r
          ),
        };
      else if (url.endsWith('/othex/radios')) answer = list;
      return Promise.resolve({
        ok: status < 400,
        status,
        statusText: '',
        json: () => Promise.resolve(answer),
        text: () => Promise.resolve(JSON.stringify(answer)),
      });
    })
  );
}

function use(next: OthexRadiosState) {
  list = next;
  act(() => setRadiosState(next));
}

beforeEach(() => {
  calls = [];
  configStatus = 200;
  readStatus = 200;
  answering = 2;
  unnamed = false;
  window.localStorage.clear();
  resetRadioChoice();
  resetOthexNavForTests();
  list = listOf(NODES(2));
  stubServer();
  h.shell = {
    sidebarProps: { contacts: [], channels: [] },
    settingsProps: {
      config: CONFIG,
      appSettings: { flood_scope: '', known_regions: [], max_radio_contacts: 200 },
      health: HEALTH,
      onSave: vi.fn().mockResolvedValue(undefined),
      onReboot: vi.fn().mockResolvedValue(undefined),
    },
  };
});
afterEach(() => vi.unstubAllGlobals());

it('says when a radio is starting, and lets it be picked', () => {
  const starting = radio(2, 'Hill', { online: false, ready: false, sync: SETUP });
  expect(radioOptionLabel(starting)).toBe('Hill (starting)');
  expect(radioOptionLabel(radio(2, 'Hill', { ready: false }))).toBe('Hill (starting)');
  expect(radioOptionLabel(radio(2, 'Hill'))).toBe('Hill');
  const off = radio(3, 'Boat', { online: false, ready: false });
  expect(radioOptionLabel(off)).toBe('Boat (offline)');
  expect([starting, off].map((r) => canPickRadio(r, null))).toEqual([true, false]);
  expect(canPickRadio(off, 3)).toBe(true);
});

it('says what the server did not accept in words', async () => {
  const detail = [{ loc: ['body'], msg: 'Value error, At most three decimals' }];
  const res = { ok: false, status: 422, statusText: 'x', json: () => Promise.resolve({ detail }) };
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(res));
  await expect(radioApi.status()).rejects.toThrow(/^At most three decimals$/);
});

describe('the pick and the default', () => {
  it('keeps the pick over a refresh, also when it is "auto"', () => {
    use(listOf(NODES(3), 2));
    expect(getChosenRadio()).toBe(2); // nobody picked here: the default
    setChosenRadio(3);
    reloadRadioPick();
    expect(getChosenRadio()).toBe(3);
    setChosenRadio(null);
    reloadRadioPick();
    expect(getChosenRadio()).toBeNull();
  });

  it('is not shared by installations on one host, whose radios have the same ids', () => {
    use(listOf(NODES(3)));
    setChosenRadio(3);
    for (const [path, pick] of [
      ['/cabin/', 2],
      ['/boat/', 1],
    ] as const) {
      window.history.replaceState(null, '', path);
      reloadRadioPick();
      expect(getChosenRadio()).toBeNull();
      setChosenRadio(pick);
    }
    for (const [path, pick] of [
      ['/cabin/#settings/radio', 2],
      ['/boat/', 1],
      ['/', 3],
    ] as const) {
      window.history.replaceState(null, '', path);
      reloadRadioPick();
      expect(getChosenRadio()).toBe(pick);
    }
  });

  it('comes back after a refresh when the switch was only for now', () => {
    use(listOf(NODES(2)));
    setChosenRadio(2);
    setChosenRadio(null, { remember: false });
    expect(getChosenRadio()).toBeNull();
    reloadRadioPick();
    expect(getChosenRadio()).toBe(2);
  });

  it('forgets a pick whose radio is gone, and a default nobody has', () => {
    use(listOf(NODES(3)));
    setChosenRadio(3);
    use(listOf(NODES(2), 9));
    expect(getChosenRadio()).toBeNull();
    use(listOf(NODES(3), 9));
    expect(getChosenRadio()).toBeNull(); // the old pick does not come back
  });
});

describe('late answers', () => {
  const later = <T,>() => {
    let done!: (v: T) => void;
    const promise = new Promise<T>((r) => (done = r));
    return { promise, done };
  };
  const answer = (body: unknown) => ({ ok: true, status: 200, json: () => Promise.resolve(body) });

  it('a list asked for before the default was saved does not bring the old one back', async () => {
    use(listOf(NODES(3)));
    const old = later<unknown>();
    const gets = [old.promise, Promise.resolve(answer(listOf(NODES(3), 2)))];
    vi.stubGlobal(
      'fetch',
      vi.fn((_u: string, init?: RequestInit) =>
        init?.method === 'PATCH' ? Promise.resolve(answer({})) : gets.shift()
      )
    );
    const poll = refreshRadios();
    await saveDefaultRadio(2);
    old.done(answer(listOf(NODES(3), null)));
    await poll;
    expect(getChosenRadio()).toBe(2);
  });

  it('a slow save of the default does not undo a newer pick', async () => {
    use(listOf(NODES(3)));
    const slow = later<unknown>();
    vi.stubGlobal(
      'fetch',
      vi.fn(() => slow.promise)
    );
    const saving = saveDefaultRadio(2);
    setChosenRadio(3);
    slow.done(answer({}));
    await saving;
    expect(getChosenRadio()).toBe(3);
  });

  it('a slow save of the default does not undo a pick of another tab', async () => {
    use(listOf(NODES(3)));
    setChosenRadio(1);
    const key = Object.keys(localStorage).find((k) => localStorage.getItem(k) === '1')!;
    const slow = later<unknown>();
    vi.stubGlobal(
      'fetch',
      vi.fn(() => slow.promise)
    );
    const saving = saveDefaultRadio(2);
    localStorage.setItem(key, '3'); // the other tab
    slow.done(answer({}));
    await saving;
    expect(getChosenRadio()).toBe(2); // this tab follows the default
    expect(localStorage.getItem(key)).toBe('3');
    // a pick from before goes, as this device follows the default from now on
    await saveDefaultRadio(1);
    expect(localStorage.getItem(key)).toBeNull();
  });

  it('saves of the default run in turn, and a failed one does not hide the one before', async () => {
    use(listOf(NODES(3)));
    const slow = later<unknown>();
    const asked: unknown[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn((_u: string, init: RequestInit) => {
        const { radio_id } = JSON.parse(String(init.body)) as { radio_id: number };
        asked.push(radio_id);
        return radio_id === 2
          ? slow.promise
          : Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
      })
    );
    const first = saveDefaultRadio(2);
    const second = saveDefaultRadio(3).catch((e: Error) => e.message);
    await Promise.resolve();
    expect(asked).toEqual([2]);
    slow.done(answer({}));
    await first;
    expect(await second).toBe('The default radio was not saved.');
    expect(asked).toEqual([2, 3]);
    expect(getChosenRadio()).toBe(2);
  });

  it('asks the server what it holds when a save got no answer', async () => {
    use(listOf(NODES(3)));
    vi.stubGlobal(
      'fetch',
      vi.fn((_u: string, init?: RequestInit) =>
        init?.method === 'PATCH'
          ? Promise.reject(new TypeError('connection lost'))
          : Promise.resolve(answer(listOf(NODES(3), 2)))
      )
    );
    await expect(saveDefaultRadio(2)).rejects.toThrow('No answer from the server');
    await vi.waitFor(() => expect(getChosenRadio()).toBe(2));
  });

  it('a refusal that never arrives in full does not hold up the next save', async () => {
    use(listOf(NODES(3)));
    vi.useFakeTimers();
    try {
      let saves = 0;
      vi.stubGlobal(
        'fetch',
        vi.fn((_u: string, init?: RequestInit) => {
          if (init?.method !== 'PATCH') return Promise.resolve(answer(listOf(NODES(3))));
          saves += 1;
          if (saves > 1) return Promise.resolve(answer({}));
          const cut = () =>
            new Promise((_, reject) =>
              init.signal!.addEventListener('abort', () => reject(new Error('aborted')))
            );
          return Promise.resolve({ ok: false, status: 502, json: cut });
        })
      );
      const first = saveDefaultRadio(2).catch((e: Error) => e.message);
      const second = saveDefaultRadio(3);
      await vi.advanceTimersByTimeAsync(15_000);
      expect(await first).toBe('The default radio was not saved.');
      await second;
      expect(getChosenRadio()).toBe(3);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('the switcher in the status bar', () => {
  const bar = () =>
    render(<StatusBar health={HEALTH} config={CONFIG as never} onSettingsClick={vi.fn()} />);

  it('is not there with one radio', () => {
    use(listOf(NODES(1)));
    bar();
    expect(screen.queryByTestId('othex-header-radio')).toBeNull();
  });

  it('lists any number of radios under their own labels', () => {
    use(listOf([...NODES(8), radio(9, 'boat', { online: false }), radio(10, 'Cabin on the hill')]));
    bar();
    const options = within(screen.getByRole('combobox', { name: 'Radio' })).getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual([
      'Best radio (auto)',
      ...NODES(8).map((r) => r.label),
      'boat (offline)',
      'Cabin on the hill',
    ]);
    expect(options[9]).toBeDisabled();
    expect(options[10]).toBeEnabled();
  });

  it('shows the picked radio: its state, battery, name and key', () => {
    use(listOf([radio(1, 'node1'), radio(2, 'node2', { battery_mv: 3500 })]));
    bar();
    expect(screen.getByText('Acme node1')).toBeInTheDocument();
    fireEvent.change(screen.getByRole('combobox', { name: 'Radio' }), { target: { value: '2' } });
    expect(getChosenRadio()).toBe(2);
    expect(screen.getByText('Acme node2')).toBeInTheDocument();
    expect(screen.getByTitle(`${KEY(2)} (click to copy)`)).toBeInTheDocument();
    // it dropped off: the bar says so, and offers no Reconnect (that is the main radio's)
    use(listOf([radio(1, 'node1'), radio(2, 'node2', { online: false })]));
    expect(screen.getByRole('status', { name: 'Radio Disconnected' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconnect' })).toBeNull();
    expect(getChosenRadio()).toBe(2); // never switches by itself
  });

  it('shows another radio while the main one has not answered yet', () => {
    use(listOf(NODES(2)));
    act(() => setChosenRadio(2));
    render(<StatusBar health={HEALTH} config={null} onSettingsClick={vi.fn()} />);
    expect(screen.getByText('Acme node2')).toBeInTheDocument();
    expect(screen.getByTitle(`${KEY(2)} (click to copy)`)).toBeInTheDocument();
  });

  it('is in the menu too', () => {
    use(listOf(NODES(2)));
    render(<MenuStatusStrip health={HEALTH} config={CONFIG as never} onSettingsClick={vi.fn()} />);
    expect(screen.getByRole('combobox', { name: 'Radio' })).toBeInTheDocument();
  });

  it('closes the menu when the pick opens another radio in Radio controls', async () => {
    use(listOf(NODES(3)));
    const onClose = vi.fn();
    const menu = { health: HEALTH, config: CONFIG as never, onSettingsClick: vi.fn(), onClose };
    render(<MenuStatusStrip {...menu} />);
    const select = screen.getByRole('combobox', { name: 'Radio' });
    fireEvent.change(select, { target: { value: '3' } });
    expect(onClose).not.toHaveBeenCalled(); // no page to look at: the menu stays

    act(() => openOthexPage({ page: 'radio', arg: '1' }));
    const release = pushBackLayer(vi.fn()); // the open menu
    const entries = window.history.length;
    fireEvent.change(select, { target: { value: '2' } });
    expect(onClose).toHaveBeenCalledTimes(1);
    release();
    await new Promise((done) => setTimeout(done, 400));
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '2' });
    expect(window.location.hash).toBe('#othex/radio/2');
    expect(window.history.length).toBe(entries); // Back leads to the page before, not the menu
  });

  it('moves Radio controls along only when that page is open', () => {
    use(listOf(NODES(3)));
    bar();
    const select = screen.getByRole('combobox', { name: 'Radio' });
    fireEvent.change(select, { target: { value: '3' } });
    expect(getOthexRoute()).toBeNull();
    act(() => openOthexPage({ page: 'radio' }));
    fireEvent.change(select, { target: { value: '2' } });
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '2' });
  });

  it('keeps the radio shown when the pick goes back to auto', async () => {
    use(listOf(NODES(3)));
    act(() => setChosenRadio(2));
    act(() => openOthexPage({ page: 'radio' }));
    bar();
    const select = screen.getByRole('combobox', { name: 'Radio' });
    fireEvent.change(select, { target: { value: 'auto' } });
    expect(getChosenRadio()).toBeNull();
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '2' });
    fireEvent.change(select, { target: { value: '3' } });
    act(() => openOthexPage({ page: 'radio', arg: '1' })); // the page's own switcher
    fireEvent.change(select, { target: { value: 'auto' } });
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '1' });
  });

  it('names the state of another radio in the words of the bar', () => {
    expect(headerRadioState(radio(2, 'x'))).toBe('connected');
    expect(headerRadioState(radio(2, 'x', { ready: false }))).toBe('initializing');
    expect(headerRadioState(radio(2, 'x', { online: false, connecting: true }))).toBe('connecting');
    expect(headerRadioState(radio(2, 'x', { online: false, enabled: false }))).toBe('paused');
    expect(headerRadioState(radio(2, 'x', { online: false }))).toBe('disconnected');
  });
});

describe('Radio controls for several radios', () => {
  it('switches with buttons and leaves the sending radio alone', async () => {
    use(listOf(NODES(3)));
    render(<RadioPage />);
    const group = screen.getByRole('radiogroup', { name: 'Radio' });
    expect(within(group).getByRole('radio', { name: /node1/ })).toBeChecked();
    fireEvent.click(within(group).getByRole('radio', { name: /node3/ }));
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '3' });
    expect(getChosenRadio()).toBeNull();
    await act(async () => {});
  });

  it('uses one list for many radios', async () => {
    use(listOf(NODES(9)));
    render(<RadioPage arg="1" />);
    expect(screen.queryByRole('radiogroup', { name: 'Radio' })).toBeNull();
    fireEvent.change(screen.getByRole('combobox', { name: 'Radio' }), { target: { value: '9' } });
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '9' });
    await act(async () => {});
  });

  it('opens on the radio that sends', async () => {
    use(listOf(NODES(2), 2));
    render(<RadioPage />);
    expect(await screen.findByTestId('othex-extra-radio-summary')).toBeInTheDocument();
  });

  it('shows another radio with its own settings and saves only to it', async () => {
    use(listOf(NODES(2)));
    render(<RadioPage arg="2" />);
    expect(await screen.findByText('9 dBm')).toBeInTheDocument();
    // what belongs to the main radio or the app stays out
    for (const title of ['Repeaters', 'Backup', 'Connection'])
      expect(screen.queryByRole('button', { name: new RegExp(`^${title}`) })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /^Identity/ }));
    expect(screen.queryByLabelText(/private key/i)).toBeNull();
    const name = screen.getByLabelText(/name/i);
    expect(name).toHaveValue('Acme node2');
    fireEvent.change(name, { target: { value: 'Acme two' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Acme node2 (node2)');
    await act(async () => {
      fireEvent.click(within(dialog).getAllByRole('button')[1]);
    });
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({
      method: 'PATCH',
      url: expect.stringMatching(/\/othex\/radios\/2\/config$/),
      body: { confirm: true, device: KEY(2), update: { name: 'Acme two' } },
    });
    const main = (h.shell as { settingsProps: { onSave: unknown } }).settingsProps.onSave;
    expect(main).not.toHaveBeenCalled();
  });

  it('never confirms with the name of one radio and the key of another', async () => {
    use(listOf(NODES(2)));
    answering = 7; // moved to another radio; the list does not know yet
    render(<RadioPage arg="2" />);
    expect(await screen.findByText(/A different radio answers as node2 now/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^Identity/ }));
    const name = screen.getByLabelText(/name/i);
    expect(name).toHaveValue('Acme node7');
    fireEvent.change(name, { target: { value: 'Acme two' } });
    expect(screen.getByRole('button', { name: /^Save/ })).toBeDisabled();
    // the list is asked for again, and once it names the same radio the controls unlock
    const asked = vi.mocked(fetch).mock.calls.map(([u]) => String(u));
    expect(asked.some((u) => u.endsWith('/othex/radios'))).toBe(true);
    use(listOf([radio(1, 'node1'), radio(2, 'node2', { name: 'old name', pubkey: KEY(7) })]));
    await waitFor(() => expect(screen.queryByText(/A different radio answers/)).toBeNull());
    fireEvent.change(screen.getByLabelText(/name/i), { target: { value: 'Acme two' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('Acme node7 (node2)');
  });

  it('locks settings that may be old until the radio is read again', async () => {
    use(listOf(NODES(2)));
    render(<RadioPage arg="2" />);
    fireEvent.click(await screen.findByRole('button', { name: /^Identity/ }));
    fireEvent.change(screen.getByLabelText(/name/i), { target: { value: 'Acme two' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    const dialog = await screen.findByRole('dialog');
    configStatus = readStatus = 502;
    await act(async () => {
      fireEvent.click(within(dialog).getAllByRole('button')[1]);
    });
    const note = await screen.findByTestId('othex-settings-unread');
    expect(screen.getByRole('button', { name: /^Save/ })).toBeDisabled();
    readStatus = 200;
    fireEvent.click(within(note).getByRole('button', { name: 'Read again' }));
    await waitFor(() => expect(screen.queryByTestId('othex-settings-unread')).toBeNull());
    fireEvent.change(screen.getByLabelText(/name/i), { target: { value: 'Acme two' } });
    expect(screen.getByRole('button', { name: /^Save/ })).toBeEnabled();
  });

  it('never gives a radio without a name the name of the one before', async () => {
    unnamed = true;
    use(listOf(NODES(2)));
    render(<RadioPage arg="2" />);
    fireEvent.click(await screen.findByRole('button', { name: /^Identity/ }));
    fireEvent.change(screen.getByLabelText(/name/i), { target: { value: 'Acme two' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(`Radio ${KEY(2).slice(0, 8)} without a name`);
    expect(dialog).not.toHaveTextContent('Acme node2');
  });

  it('says so when the radio is offline and never asks it', async () => {
    use(listOf([radio(1, 'node1'), radio(2, 'node2', { online: false })]));
    render(<RadioPage arg="2" />);
    expect(await screen.findByText(/node2 is not connected/)).toBeInTheDocument();
    const urls = vi.mocked(fetch).mock.calls.map(([u]) => String(u));
    expect(urls.some((u) => u.includes('/radios/2/'))).toBe(false);
  });

  it('says that a radio is gone instead of showing another one', async () => {
    use(listOf(NODES(2)));
    render(<RadioPage arg="77" />);
    expect(screen.getByText('This radio is no longer in your profile.')).toBeInTheDocument();
    await act(async () => {});
    expect(vi.mocked(fetch).mock.calls.some(([u]) => String(u).includes('/config'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Open radio controls' }));
    expect(getOthexRoute()).toMatchObject({ page: 'radio' });
    expect(getOthexRoute()?.arg).toBeFalsy();
  });
});

describe('My radios and Settings', () => {
  it('renames any radio and saves the default', async () => {
    use(listOf(NODES(2)));
    render(<RadiosPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Rename node2' }));
    const field = screen.getByLabelText('Name in this app');
    fireEvent.change(field, { target: { value: 'Boat' } });
    fireEvent.submit(field.closest('form')!);
    expect(await screen.findByRole('button', { name: 'Rename Boat' })).toBeInTheDocument();
    expect(calls[0]).toMatchObject({ method: 'PATCH', body: { label: 'Boat' } });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('Default radio'), { target: { value: '2' } });
    });
    expect(calls[1]).toMatchObject({ method: 'PATCH', body: { radio_id: 2 } });
    expect(getChosenRadio()).toBe(2);
    fireEvent.click(screen.getByRole('button', { name: 'Radio controls for Boat' }));
    expect(getOthexRoute()).toEqual({ page: 'radio', arg: '2' });
  });

  it('lists every radio in Settings with its controls', async () => {
    use(listOf(NODES(3)));
    render(<RadioSettingsCard health={HEALTH} onDisconnect={vi.fn()} onReconnect={vi.fn()} />);
    const items = within(screen.getByTestId('othex-settings-radios')).getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(screen.getByLabelText('Default radio')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Controls for node3' }));
    await waitFor(() => expect(getOthexRoute()).toEqual({ page: 'radio', arg: '3' }));
  });
});
