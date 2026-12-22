import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const h = vi.hoisted(() => ({ shell: null as unknown }));

vi.mock('../nav', () => ({
  useOthexShellContext: () => h.shell,
  navigateOthex: vi.fn(),
}));

import RadioPage, {
  PROTECTED_LINE,
  radioDisplayName,
  radioLockNote,
  SECTION_ORDER,
} from '../pages/RadioPage';

const CONFIG = {
  name: 'Acme Ridge',
  public_key: 'ab'.repeat(32),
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

const APP = {
  flood_scope: '',
  known_regions: [],
  max_radio_contacts: 200,
  advert_interval: 0,
  auto_resend_channel: false,
};

function makeShell() {
  return {
    sidebarProps: { contacts: [], channels: [] },
    settingsProps: {
      config: CONFIG,
      appSettings: APP,
      health: { radio_connected: true, radio_state: 'connected', connection_info: 'TCP 10.0.0.5' },
      onSave: vi.fn().mockResolvedValue(undefined),
      onSaveAppSettings: vi.fn().mockResolvedValue(undefined),
      onSetPrivateKey: vi.fn().mockResolvedValue(undefined),
      onReboot: vi.fn().mockResolvedValue(undefined),
      onDisconnect: vi.fn().mockResolvedValue(undefined),
      onReconnect: vi.fn().mockResolvedValue(undefined),
      onAdvertise: vi.fn().mockResolvedValue(undefined),
      onDiscoverMesh: vi.fn().mockResolvedValue(undefined),
      onDiscoverRegions: vi.fn().mockResolvedValue(undefined),
      meshDiscovery: null,
      meshDiscoveryLoadingTarget: null,
      regionDiscovery: null,
      regionDiscoveryLoading: false,
    },
  };
}

const SCHEDULER = {
  mode: 'listen',
  periodic_advert: false,
  periodic_sync: false,
  telemetry_collect: false,
  message_polling: false,
};

function summary(protect: boolean) {
  return {
    connected: true,
    battery_mv: 4010,
    clock: { radio_time: 1000, server_time: 1002, drift_secs: 2 },
    read_at: 1000,
    slots: { used: 12, total: 40 },
    contacts: { used: 150, max: 350 },
    last_advert_time: null,
    scheduler: SCHEDULER,
    connection: {
      connected: true,
      paused: false,
      pause_until: null,
      last_attempt_at: null,
      last_ok_at: null,
      last_error: null,
      next_attempt_at: null,
    },
    protect_radio: protect,
    read_only: false,
  };
}

type Route = (url: string, init?: RequestInit) => { status?: number; body: unknown } | undefined;

function stubServer({
  protect = true,
  readOnly = false,
  route,
}: { protect?: boolean; readOnly?: boolean; route?: Route } = {}) {
  const fetchMock = vi.fn((url: string, init?: RequestInit) => {
    const hit = route?.(url, init);
    const status = hit?.status ?? 200;
    const body = hit
      ? hit.body
      : url.includes('/othex/status')
        ? { read_only: readOnly, protect_radio: protect, scheduler: SCHEDULER }
        : url.includes('/radio/summary')
          ? summary(protect)
          : url.includes('/othex/radios')
            ? {
                profile: { name: 'Acme Ridge', updated_at: null },
                radios: [],
                read_only: false,
                note: '',
              }
            : url.endsWith('/api/radio/config')
              ? CONFIG
              : {};
    return Promise.resolve({
      ok: status < 400,
      status,
      statusText: '',
      json: () => Promise.resolve(body),
      text: () => Promise.resolve(JSON.stringify(body)),
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

/** Every POST the page made, as [url, parsed body]. */
function posts(fetchMock: ReturnType<typeof stubServer>) {
  return fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
    .map(([url, init]) => [url, JSON.parse(String((init as RequestInit).body ?? '{}'))]);
}

async function ready() {
  await waitFor(() => expect(screen.queryByTestId('othex-radio-readonly')).not.toBeInTheDocument());
}

function openSection(title: string) {
  fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${title}`) }));
}

describe('radioLockNote', () => {
  it('is null only when writes are confirmed on', () => {
    expect(radioLockNote('writable')).toBeNull();
    expect(radioLockNote('read_only')).toMatch(/read-only/);
    expect(radioLockNote('loading')).toMatch(/stay off/);
    expect(radioLockNote('error')).toMatch(/stay off/);
  });
});

describe('radioDisplayName', () => {
  it('names the main radio only when several are online', () => {
    expect(radioDisplayName('Acme Ridge', [])).toBe('Acme Ridge');
    expect(
      radioDisplayName('Acme Ridge', [{ online: true, is_primary: true, label: 'Main radio' }])
    ).toBe('Acme Ridge');
    expect(
      radioDisplayName('Acme Ridge', [
        { online: true, is_primary: true, label: 'Rooftop' },
        { online: true, is_primary: false, label: 'Pocket' },
      ])
    ).toBe('Acme Ridge (Rooftop)');
    expect(radioDisplayName(null, null)).toBe('this radio');
  });
});

describe('RadioPage', () => {
  beforeEach(() => {
    h.shell = makeShell();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows the summary card first and the sections in order', async () => {
    stubServer();
    render(<RadioPage />);
    expect(screen.getByRole('heading', { name: 'Radio controls' })).toBeInTheDocument();
    const card = screen.getByTestId('othex-radio-summary');
    expect(within(card).getByText('Acme Ridge')).toBeInTheDocument();
    await waitFor(() => expect(within(card).getByText(/12 of 40/)).toBeInTheDocument());
    const ids = [...document.querySelectorAll('[data-section-id]')].map((el) =>
      el.getAttribute('data-section-id')
    );
    expect(ids).toEqual([...SECTION_ORDER]);
    // the summary card comes before the first section
    const first = document.querySelector('[data-section-id]') as Element;
    expect(card.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // one section open at a time
    openSection('Identity');
    openSection('Location');
    expect(document.querySelectorAll('[data-open="true"]')).toHaveLength(1);
  });

  it('shows the protected line and hides controls that do nothing while protected', async () => {
    stubServer({ protect: true });
    render(<RadioPage />);
    expect(await screen.findByText(PROTECTED_LINE)).toBeInTheDocument();

    openSection('Messaging');
    expect(screen.queryByLabelText(/Max contacts on radio/)).not.toBeInTheDocument();
    expect(screen.getByText('Max contacts on radio')).toBeInTheDocument();
    expect(screen.getAllByTestId('othex-radio-inactive').length).toBeGreaterThan(0);

    openSection('Announce');
    expect(screen.queryByLabelText(/Periodic advertising interval/)).not.toBeInTheDocument();
    expect(screen.getAllByTestId('othex-radio-inactive').length).toBeGreaterThan(0);
  });

  it('shows the live controls when the radio is not protected', async () => {
    stubServer({ protect: false });
    render(<RadioPage />);
    await waitFor(() =>
      expect(screen.queryByTestId('othex-radio-readonly')).not.toBeInTheDocument()
    );
    expect(screen.queryByText(PROTECTED_LINE)).not.toBeInTheDocument();
    openSection('Messaging');
    expect(screen.getByLabelText(/Max contacts on radio/)).toBeInTheDocument();
  });

  it('asks with a diff before writing radio parameters, and writes only the change', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await waitFor(() =>
      expect(screen.queryByTestId('othex-radio-readonly')).not.toBeInTheDocument()
    );
    openSection('Radio parameters');
    fireEvent.change(screen.getByLabelText('TX power (dBm)'), { target: { value: '22' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Save radio parameters on Acme Ridge\?/)).toBeInTheDocument();
    expect(within(dialog).getByText(/TX power 17 → 22 dBm/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    await waitFor(() =>
      expect(shell.settingsProps.onSave).toHaveBeenCalledWith({ tx_power: 22 }, CONFIG.public_key)
    );
  });

  it('refuses a TX power above the radio limit without asking', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await waitFor(() =>
      expect(screen.queryByTestId('othex-radio-readonly')).not.toBeInTheDocument()
    );
    openSection('Radio parameters');
    fireEvent.change(screen.getByLabelText('TX power (dBm)'), { target: { value: '30' } });
    expect(screen.getAllByText(/22 dBm/).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(shell.settingsProps.onSave).not.toHaveBeenCalled();
  });

  it('keeps every write control off while read-only', async () => {
    stubServer({ readOnly: true });
    render(<RadioPage />);
    expect(await screen.findByTestId('othex-radio-readonly')).toHaveAttribute(
      'data-state',
      'read_only'
    );
    openSection('Identity');
    fireEvent.change(screen.getByLabelText('Radio name'), { target: { value: 'Acme Hill' } });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('sends nothing when the advert confirm is cancelled', async () => {
    const fetchMock = stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Announce');
    const before = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Flood advert' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/location \(38\.6000, -97\.5000\)/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(fetchMock.mock.calls.length).toBe(before);
    expect(shell.settingsProps.onAdvertise).not.toHaveBeenCalled();
  });

  it('sends the advert with what the confirm showed, and re-asks with the radio values after a refusal', async () => {
    let refuse = true;
    const fetchMock = stubServer({
      route: (url) => {
        if (url.endsWith('/radio/advertise'))
          return refuse
            ? { status: 409, body: { detail: "The radio's location setting changed" } }
            : { body: { status: 'ok' } };
        if (url.endsWith('/api/radio/config'))
          return { body: { ...CONFIG, advert_location_source: 'off' } };
        return undefined;
      },
    });
    render(<RadioPage />);
    await ready();
    openSection('Announce');
    fireEvent.click(screen.getByRole('button', { name: 'Flood advert' }));
    let dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Send advert' }));
    expect(await screen.findByText(/location setting changed/)).toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([
      [
        './api/othex/radio/advertise',
        {
          confirm: true,
          mode: 'flood',
          device: CONFIG.public_key,
          location: 'current',
          lat: 38.6,
          lon: -97.5,
        },
      ],
    ]);
    // the next confirm tells the truth: no location
    refuse = false;
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith('/api/radio/config'))).toBe(true)
    );
    fireEvent.click(screen.getByRole('button', { name: 'Flood advert' }));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/No location is included/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Send advert' }));
    await waitFor(() => expect(posts(fetchMock)).toHaveLength(2));
    expect(posts(fetchMock)[1][1]).toMatchObject({ location: 'off', device: CONFIG.public_key });
  });

  it('never takes over another radio that answers after a refused advert', async () => {
    const other = { ...CONFIG, name: 'Acme Valley', public_key: 'cd'.repeat(32) };
    const fetchMock = stubServer({
      route: (url) => {
        if (url.endsWith('/radio/advertise'))
          return { status: 409, body: { detail: 'A different radio is connected' } };
        if (url.endsWith('/api/radio/config')) return { body: other };
        return undefined;
      },
    });
    render(<RadioPage />);
    await ready();
    openSection('Announce');
    for (let tries = 1; tries <= 2; tries += 1) {
      fireEvent.click(screen.getByRole('button', { name: 'Flood advert' }));
      const dialog = await screen.findByRole('dialog');
      expect(dialog).toHaveTextContent('Acme Ridge');
      fireEvent.click(within(dialog).getByRole('button', { name: 'Send advert' }));
      expect(await screen.findByText(/Nothing was sent\. Reload the page/)).toBeInTheDocument();
      expect(posts(fetchMock)).toHaveLength(tries);
      expect(posts(fetchMock)[tries - 1][1]).toMatchObject({ device: CONFIG.public_key });
    }
  });

  it('saves the region only to the radio it confirmed', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Messaging');
    fireEvent.change(screen.getByLabelText(/^Flood scope/), { target: { value: 'West' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    await waitFor(() =>
      expect(shell.settingsProps.onSaveAppSettings).toHaveBeenCalledWith(
        { flood_scope: 'West' },
        CONFIG.public_key
      )
    );
  });

  it('replaces the private key only on the radio it confirmed, and cancel sends nothing', async () => {
    const fetchMock = stubServer({
      route: (url) =>
        url.endsWith('/private-key/replace')
          ? { body: { status: 'ok', rebooting: true } }
          : undefined,
    });
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Identity');
    fireEvent.change(screen.getByLabelText('Set a private key'), {
      target: { value: 'cd'.repeat(64) },
    });
    const before = fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Set private key and reboot' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/starts abababababab/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByText(/Cancelled\. Nothing was sent/)).toBeInTheDocument();
    expect(fetchMock.mock.calls.length).toBe(before);

    fireEvent.click(screen.getByRole('button', { name: 'Set private key and reboot' }));
    dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Replace key and reboot' }));
    expect(await screen.findByText(/Key set\. Reboot requested/)).toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([
      [
        './api/othex/radio/private-key/replace',
        { confirm: true, device: CONFIG.public_key, private_key: 'cd'.repeat(64) },
      ],
    ]);
    // one bound call: no unbound core key write or separate reboot
    expect(shell.settingsProps.onSetPrivateKey).not.toHaveBeenCalled();
    expect(shell.settingsProps.onReboot).not.toHaveBeenCalled();
  });

  it.each([
    ['taken', { body: { status: 'ok', rebooting: true } }, /Key set\. Reboot requested/],
    ['not confirmed', { status: 502, body: { detail: 'No answer.' } }, /No answer\./],
  ])('shows who the radio is after a new private key: %s', async (_name, answer, said) => {
    stubServer({ route: (url) => (url.endsWith('/private-key/replace') ? answer : undefined) });
    const next = makeShell();
    next.settingsProps.config = { ...CONFIG, public_key: 'cd'.repeat(32) };
    const shell = h.shell as ReturnType<typeof makeShell>;
    const onReadConfig = vi.fn(async () => {
      h.shell = next;
      view.rerender(<RadioPage />);
    });
    h.shell = { ...shell, settingsProps: { ...shell.settingsProps, onReadConfig } };
    const view = render(<RadioPage />);
    await ready();
    openSection('Identity');
    fireEvent.change(screen.getByLabelText('Set a private key'), {
      target: { value: 'cd'.repeat(64) },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Set private key and reboot' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Replace key and reboot' }));
    expect(await screen.findByText('cd'.repeat(32))).toBeInTheDocument();
    expect(screen.queryByText(CONFIG.public_key)).not.toBeInTheDocument();
    expect(screen.getByText(said)).toBeInTheDocument();
    expect(onReadConfig).toHaveBeenCalledTimes(1);
  });

  it('offers Reboot on its own after a save, behind a confirm', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Radio parameters');
    const reboot = screen.getByRole('button', { name: 'Reboot' });
    expect(reboot).toBeEnabled();
    fireEvent.click(reboot);
    let dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(shell.settingsProps.onReboot).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Reboot' }));
    dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reboot' }));
    await waitFor(() => expect(shell.settingsProps.onReboot).toHaveBeenCalledTimes(1));
    expect(shell.settingsProps.onReboot).toHaveBeenCalledWith(CONFIG.public_key);
    // with an unsaved change the same button saves first
    fireEvent.change(screen.getByLabelText('TX power (dBm)'), { target: { value: '20' } });
    expect(screen.getByRole('button', { name: 'Save and reboot' })).toBeEnabled();
  });

  it('refuses to write radio parameters another device changed since the page read them', async () => {
    stubServer({
      route: (url) =>
        url.endsWith('/api/radio/config')
          ? { body: { ...CONFIG, radio: { ...CONFIG.radio, sf: 9 } } }
          : undefined,
    });
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Radio parameters');
    fireEvent.change(screen.getByLabelText('Coding rate'), { target: { value: '8' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    expect(await screen.findByText(/changed on the radio since this page/)).toBeInTheDocument();
    expect(shell.settingsProps.onSave).not.toHaveBeenCalled();
  });

  it('sends the parameters the change was made from, for a last look by the server', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Radio parameters');
    fireEvent.change(screen.getByLabelText('Coding rate'), { target: { value: '8' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    await waitFor(() =>
      expect(shell.settingsProps.onSave).toHaveBeenCalledWith(
        { radio: { ...CONFIG.radio, cr: 8 }, radio_before: CONFIG.radio },
        CONFIG.public_key
      )
    );
  });

  it('locks the main radio too while its settings were not read', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    const onReadConfig = vi.fn().mockResolvedValue(undefined);
    h.shell = {
      ...shell,
      settingsProps: { ...shell.settingsProps, configError: 'No answer.', onReadConfig },
    };
    render(<RadioPage />);
    await ready();
    openSection('Location');
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '39' } });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    const note = screen.getByTestId('othex-settings-unread');
    expect(note).toHaveTextContent('No answer. The settings below may be old');
    fireEvent.click(within(note).getByRole('button', { name: 'Read again' }));
    expect(onReadConfig).toHaveBeenCalledTimes(1);
  });

  it('offers Read again when the very first read of the settings failed', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    const onReadConfig = vi.fn().mockResolvedValue(undefined);
    const props = { ...shell.settingsProps, config: null, configError: 'No answer.', onReadConfig };
    h.shell = { ...shell, settingsProps: props };
    render(<RadioPage />);
    const note = await screen.findByTestId('othex-settings-unread');
    expect(note).toHaveTextContent('No answer.');
    expect(note).not.toHaveTextContent('may be old');
    fireEvent.click(within(note).getByRole('button', { name: 'Read again' }));
    expect(onReadConfig).toHaveBeenCalledTimes(1);
  });

  it('writes only the coordinate that changed', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    render(<RadioPage />);
    await ready();
    openSection('Location');
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '39' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    await waitFor(() =>
      expect(shell.settingsProps.onSave).toHaveBeenCalledWith({ lat: 39 }, CONFIG.public_key)
    );
  });

  it('keeps an unsaved edit in one section when another section saves', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    const { rerender } = render(<RadioPage />);
    await ready();
    openSection('Identity');
    fireEvent.change(screen.getByLabelText('Radio name'), { target: { value: 'Acme Hill' } });
    openSection('Location');
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '39.0000004' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    await waitFor(() => expect(shell.settingsProps.onSave).toHaveBeenCalled());
    // the radio stores the latitude rounded; the page reads the new config
    shell.settingsProps.config = { ...CONFIG, lat: 39 };
    h.shell = { ...shell, settingsProps: { ...shell.settingsProps } };
    rerender(<RadioPage />);
    await waitFor(() => expect(screen.getByLabelText('Latitude')).toHaveValue(39));
    openSection('Identity');
    expect(screen.getByLabelText('Radio name')).toHaveValue('Acme Hill');
  });

  it('drops what was typed for one radio when another one answers', async () => {
    stubServer();
    const shell = h.shell as ReturnType<typeof makeShell>;
    const { rerender } = render(<RadioPage />);
    await ready();
    openSection('Identity');
    fireEvent.change(screen.getByLabelText('Radio name'), { target: { value: 'Acme Hill' } });
    shell.settingsProps.config = { ...CONFIG, name: 'Acme Valley', public_key: 'cd'.repeat(32) };
    h.shell = { ...shell, settingsProps: { ...shell.settingsProps } };
    rerender(<RadioPage />);
    await waitFor(() => expect(screen.getByLabelText('Radio name')).toHaveValue('Acme Valley'));
  });

  it('shows channel keys and the private key only after a confirm, bound to this radio', async () => {
    const fetchMock = stubServer({
      route: (url) => {
        if (url.endsWith('/radio/backup'))
          return {
            body: {
              format: 'othex-radio-backup',
              version: 1,
              exported_at: '2026-12-20T00:00:00Z',
              device: { name: 'Acme Ridge', public_key: CONFIG.public_key },
              share: null,
              channel_keys: false,
              channel_slots: [{ slot: 1, name: '#hike' }],
              contacts: [],
            },
          };
        if (url.endsWith('/radio/backup/export'))
          return {
            body: {
              format: 'othex-radio-backup',
              version: 1,
              exported_at: '2026-12-20T00:00:00Z',
              device: { name: 'Acme Ridge', public_key: CONFIG.public_key },
              share: null,
              channel_keys: true,
              channel_slots: [
                { slot: 1, name: '#hike', key: '00'.repeat(16), share: 'meshcore://fake' },
              ],
              contacts: [],
            },
          };
        return undefined;
      },
    });
    render(<RadioPage />);
    await ready();
    openSection('Backup');
    await screen.findByTestId('othex-radio-backup');
    expect(screen.queryByRole('button', { name: /Copy link for/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show channel keys' }));
    let dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(posts(fetchMock)).toEqual([]);
    expect(screen.queryByRole('button', { name: /Copy link for/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show channel keys' }));
    dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Show channel keys' }));
    expect(await screen.findByRole('button', { name: 'Copy link for #hike' })).toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([
      ['./api/othex/radio/backup/export', { confirm: true, device: CONFIG.public_key }],
    ]);
  });

  describe('when another radio connects', () => {
    /** The page as it is once the main radio is another one. */
    function swapRadio(view: ReturnType<typeof render>) {
      const next = makeShell();
      next.settingsProps.config = { ...CONFIG, name: 'Acme Valley', public_key: 'cd'.repeat(32) };
      h.shell = next;
      view.rerender(<RadioPage />);
    }

    it('forgets a private key typed for the one before', async () => {
      stubServer();
      const view = render(<RadioPage />);
      await ready();
      openSection('Identity');
      const field = () => screen.getByLabelText<HTMLInputElement>(/private key/i);
      fireEvent.change(field(), { target: { value: '12'.repeat(64) } });
      expect(field().value).toBe('12'.repeat(64));
      swapRadio(view);
      expect(field().value).toBe('');
    });

    it('drops a location asked for before', async () => {
      stubServer();
      const answers: PositionCallback[] = [];
      const position = { coords: { latitude: 40.5, longitude: -90.5 } } as GeolocationPosition;
      vi.stubGlobal('navigator', {
        ...navigator,
        geolocation: { getCurrentPosition: (ok: PositionCallback) => answers.push(ok) },
      });
      const view = render(<RadioPage />);
      await ready();
      openSection('Location');
      const lat = () => screen.getByLabelText<HTMLInputElement>('Latitude').value;
      const ask = () => fireEvent.click(screen.getByRole('button', { name: /location$/ }));
      ask();
      swapRadio(view);
      act(() => answers[0](position));
      expect(lat()).toBe('38.6');
      ask();
      act(() => answers[1](position));
      expect(lat()).toBe('40.500000');
    });
  });
});

describe('RadioPage auto-add contacts', () => {
  beforeEach(() => {
    h.shell = makeShell();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const READ = {
    config: 0x05, // overwrite oldest + repeaters
    overwrite_oldest: true,
    types: { chat: false, repeater: true, room: false, sensor: false },
    max_hops: 0,
    adds_every_type: false,
    device: 'ab'.repeat(32),
    read_at: Math.floor(Date.now() / 1000),
    protect_radio: true,
    read_only: false,
    server_sets_overwrite: false,
  };

  function autoaddServer(
    read: Record<string, unknown> = READ,
    opts: { protect?: boolean; readOnly?: boolean; save?: { status?: number; body: unknown } } = {}
  ) {
    return stubServer({
      protect: opts.protect ?? true,
      readOnly: opts.readOnly,
      route: (url, init) => {
        if (!url.endsWith('/radio/autoadd')) return undefined;
        if (init?.method === 'POST')
          return (
            opts.save ?? {
              body: {
                ...read,
                config: 0x07,
                types: { chat: true, repeater: true, room: false, sensor: false },
                max_hops: 3,
                status: 'ok',
              },
            }
          );
        return { body: { ...read } }; // a new object per read, like a real answer
      },
    });
  }

  const gets = (fetchMock: ReturnType<typeof stubServer>) =>
    fetchMock.mock.calls.filter(
      ([url, init]) =>
        String(url).endsWith('/radio/autoadd') &&
        (init as RequestInit | undefined)?.method !== 'POST'
    ).length;

  const sw = (name: string) => screen.getByRole('switch', { name });

  it('shows what the radio holds and writes only the change after a confirm', async () => {
    const fetchMock = autoaddServer();
    render(<RadioPage />);
    await ready();
    expect(gets(fetchMock)).toBe(0); // nothing is read from the radio until the group opens
    openSection('Auto-add contacts');
    await screen.findByText(/What the radio does with a node it hears for the first time/);
    expect(sw('Add every type')).toHaveAttribute('aria-checked', 'false');
    expect(sw('Companions')).toHaveAttribute('aria-checked', 'false');
    expect(sw('Repeaters')).toHaveAttribute('aria-checked', 'true');
    expect(sw('Room servers')).toHaveAttribute('aria-checked', 'false');
    expect(sw('Sensors')).toHaveAttribute('aria-checked', 'false');
    expect(sw('Overwrite oldest when full')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('radiogroup', { name: 'Maximum hops' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Any' })).toHaveAttribute('aria-checked', 'true');
    expect(
      screen.getByText(/saving writes only these settings to the radio, once/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/The server turns this on/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

    fireEvent.click(sw('Companions'));
    fireEvent.click(screen.getByRole('radio', { name: '2 hops' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    expect(
      within(dialog).getByText(/Save the auto-add settings on Acme Ridge\?/)
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText(/once\. Nothing else on the radio changes/)
    ).toBeInTheDocument();
    expect(within(dialog).getByText(/Companions off → on/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Maximum hops Any → 2 hops/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/Repeaters/)).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([
      [
        './api/othex/radio/autoadd',
        {
          confirm: true,
          device: 'ab'.repeat(32),
          seen: { config: 0x05, max_hops: 0, adds_every_type: false },
          types: { chat: true },
          max_hops: 3,
        },
      ],
    ]);
    // the radio's answer is what the group shows now
    expect(sw('Companions')).toHaveAttribute('aria-checked', 'true');
  });

  it('never saves the values of one radio on another', async () => {
    const fetchMock = autoaddServer({ ...READ, device: 'cd'.repeat(32) });
    render(<RadioPage />);
    await ready();
    openSection('Auto-add contacts');
    await screen.findByText(/What the radio does with a node it hears for the first time/);
    fireEvent.click(sw('Companions'));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(/A different radio is connected now/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([]);
  });

  it('sends nothing when the confirm is cancelled', async () => {
    const fetchMock = autoaddServer();
    render(<RadioPage />);
    await ready();
    openSection('Auto-add contacts');
    fireEvent.click(await screen.findByRole('switch', { name: 'Overwrite oldest when full' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Overwrite oldest when full on → off/)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByText(/Cancelled\. Nothing was sent/)).toBeInTheDocument();
    expect(posts(fetchMock)).toEqual([]);
  });

  it('turns the type switches off while every type is added, and keeps Save off read-only', async () => {
    autoaddServer({ ...READ, adds_every_type: true }, { readOnly: true });
    render(<RadioPage />);
    expect(await screen.findByTestId('othex-radio-readonly')).toBeInTheDocument();
    openSection('Auto-add contacts');
    expect(await screen.findByRole('switch', { name: 'Repeaters' })).toBeDisabled();
    // 1.2.0: the note is said once, under the master switch
    expect(screen.getAllByText('Turn off Add every type to choose individual types.')).toHaveLength(
      1
    );
    expect(screen.queryByText(/Used only while Add every type is off/)).not.toBeInTheDocument();
    expect(
      screen.getAllByRole('switch', { name: /Companions|Repeaters|Room servers|Sensors/ })
    ).toHaveLength(4);
    fireEvent.click(sw('Add every type'));
    expect(sw('Repeaters')).not.toBeDisabled();
    expect(screen.queryByTestId('othex-autoadd-types-note')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  });

  it('says when the server sets overwrite itself and when the radio does not report a value', async () => {
    autoaddServer(
      {
        ...READ,
        max_hops: null,
        adds_every_type: null,
        protect_radio: false,
        server_sets_overwrite: true,
      },
      { protect: false }
    );
    render(<RadioPage />);
    await ready();
    openSection('Auto-add contacts');
    expect(
      await screen.findByText(/The server turns this on when it loads contacts/)
    ).toBeInTheDocument();
    expect(screen.getByText('This radio does not report this setting.')).toBeInTheDocument();
    expect(screen.getByText('This radio does not report a distance limit.')).toBeInTheDocument();
    expect(screen.getByText('Maximum hops')).toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: 'Any' })).not.toBeInTheDocument();
    expect(screen.queryByText(/saving writes only these settings/)).not.toBeInTheDocument();
    expect(sw('Repeaters')).not.toBeDisabled();
  });

  it('keeps Save off while a read again has failed', async () => {
    let fail = false;
    stubServer({
      route: (url, init) => {
        if (!url.endsWith('/radio/autoadd') || init?.method === 'POST') return undefined;
        return fail
          ? { status: 504, body: { detail: 'The radio is busy. Try again in a moment.' } }
          : { body: { ...READ } };
      },
    });
    render(<RadioPage />);
    await ready();
    openSection('Auto-add contacts');
    await screen.findByRole('switch', { name: 'Sensors' });
    fail = true;
    fireEvent.click(screen.getByRole('button', { name: 'Read again' }));
    expect(
      await screen.findByText(/The radio did not answer the last read: .*Read again before saving/)
    ).toBeInTheDocument();
    expect(sw('Repeaters')).toHaveAttribute('aria-checked', 'true'); // the last values stay
    fireEvent.click(sw('Sensors'));
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Read again' }));
    await waitFor(() =>
      expect(screen.queryByText(/did not answer the last read/)).not.toBeInTheDocument()
    );
    fireEvent.click(sw('Sensors'));
    expect(screen.getByRole('button', { name: 'Save' })).not.toBeDisabled();
  });

  it('shows a refused save and reads the radio again', async () => {
    const changed =
      'The auto-add settings changed on the radio since this page read them. Nothing was written. Read them again and try again.';
    const fetchMock = autoaddServer(READ, { save: { status: 409, body: { detail: changed } } });
    render(<RadioPage />);
    await ready();
    openSection('Auto-add contacts');
    fireEvent.click(await screen.findByRole('switch', { name: 'Sensors' }));
    const before = gets(fetchMock);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Write settings' }));
    expect(await screen.findByText(changed)).toBeInTheDocument();
    await waitFor(() => expect(gets(fetchMock)).toBe(before + 1));
    await waitFor(() => expect(sw('Sensors')).toHaveAttribute('aria-checked', 'false'));
  });
});
