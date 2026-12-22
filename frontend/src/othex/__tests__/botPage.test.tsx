import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

import BotPage, { forgetUnsavedBotEdits } from '../pages/BotPage';
import { parseList, friendlyError, BotApiError } from '../bot/api';

const CHANNEL_KEY = '0123456789ABCDEF0123456789ABCDEF';
const ADA = 'a1'.repeat(32);

/** The patch without its revision fields. */
function strip(body: unknown): Record<string, unknown> {
  const { _base: _b, _base_revision: _r, ...rest } = body as Record<string, unknown>;
  return rest;
}

function patches(): Record<string, unknown>[] {
  return calls.filter((c) => c.method === 'PATCH').map((c) => c.body as Record<string, unknown>);
}

function settings(overrides: Record<string, unknown> = {}) {
  return {
    enabled: false,
    dm_enabled: true,
    dm_open: false,
    commands: { ping: true, test: true, path: true, help: true, weather: true, ask: false },
    channels: {},
    dm_allow: [],
    name_allow_enabled: false,
    name_allow: [],
    ban_keys: [],
    ban_names: [],
    admins: [],
    limits: {
      global_seconds: 10,
      per_user_seconds: 30,
      per_channel_seconds: 15,
      tx_spacing_seconds: 1,
      tx_delay_ms: 250,
      cooldown_queue_seconds: 5,
      llm_user_daily: 10,
      llm_global_daily: 100,
    },
    quiet: { enabled: false, start: '22:00', end: '07:00' },
    timezone: '',
    llm: {
      model: 'opencode-go/deepseek-v4.1-flash',
      max_tokens: 1000,
      answer_max_chars: 135,
      timeout_seconds: 20,
      price_in_per_m: 0,
      price_out_per_m: 0,
      disable_thinking: false,
      operator_name: '',
    },
    weather_units: 'imperial',
    private_channel: { name: 'othex-bot', key_hex: '' },
    max_age_seconds: 600,
    onboarding: { text: '', first_contact: false },
    label: 'Othex bot',
    old_labels: [],
    paused: false,
    paused_until: 0,
    ...overrides,
  };
}

function status(overrides: Record<string, unknown> = {}) {
  return {
    read_only: false,
    bots_disabled: null,
    radio_name: 'Acme Base',
    llm_url: 'https://llm.example/v1',
    key_file: { status: 'missing', source: 'none', env_name: 'MESHCORE_OTHEX_BOT_KEY_FILE' },
    limits: { max_bytes: 155, max_parts: 3 },
    private_channel: {
      name: 'othex-bot',
      key_hex: '',
      link: '',
      qr: null,
      qr_note: 'No QR library is installed on the server, so only the link is shown.',
    },
    will_reply: false,
    now: 1_800_000_000,
    commands: [
      {
        name: 'ping',
        usage: 'ping',
        help: 'Replies pong with hops and signal.',
        who: 'all',
        budget: 1,
        default_on: true,
        aliases: [],
        dm_only: false,
        needs_prefix: false,
      },
      {
        name: 'status',
        usage: '!status',
        help: 'Bot state, for admins.',
        who: 'admin',
        budget: 1,
        default_on: true,
        aliases: [],
        dm_only: true,
        needs_prefix: true,
      },
    ],
    ...overrides,
  };
}

interface Call {
  url: string;
  method: string;
  body: unknown;
}

let calls: Call[];
type Reply = { status?: number; json: unknown };
let handlers: Record<string, (body: unknown) => Reply | Promise<Reply>>;

/** A reply the test lets go of later (to hold a request in flight). */
function deferred() {
  let release: (r: Reply) => void = () => undefined;
  const promise = new Promise<Reply>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

function json(statusCode: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: statusCode,
    headers: { 'Content-Type': 'application/json' },
  });
}

beforeEach(() => {
  forgetUnsavedBotEdits();
  calls = [];
  handlers = {
    'GET settings': () => ({ json: { settings: settings(), status: status() } }),
    'GET channels': () => ({
      json: [{ key: CHANNEL_KEY, name: '#acme-test', is_hashtag: true }],
    }),
    'GET contacts': () => ({
      json: [{ public_key: ADA, name: 'Ada', type: 1, last_seen: 1_800_000_000 }],
    }),
    'GET log': () => ({ json: { entries: [], now: 1_800_000_000, kinds: [] } }),
    'GET commands': () => ({ json: { day: '2026-12-20', commands: [], days: [] } }),
    'PATCH settings': (body) => ({
      json: { settings: settings(strip(body)), status: status() },
    }),
    'GET totals': () => ({
      json: {
        today: {
          day: '2026-12-20',
          triggers: 4,
          replies: 3,
          llm_calls: 1,
          tokens_in: 20,
          tokens_out: 8,
          cost: 0,
          answered: 3,
          skipped: 1,
          failed: 0,
        },
        outcomes: [{ day: '2026-12-20', heard: 4, answered: 3, skipped: 1, failed: 0 }],
        days: [
          {
            day: '2026-12-20',
            triggers: 4,
            replies: 3,
            llm_calls: 1,
            tokens_in: 20,
            tokens_out: 8,
            cost: 0,
          },
        ],
        price_note: 'Cost uses your price per 1M tokens.',
      },
    }),
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body });
      const path = url.split('?')[0];
      const name = path.endsWith('/api/channels')
        ? 'channels'
        : path.endsWith('/api/contacts')
          ? 'contacts'
          : path.replace('./api/othex/bot/', '');
      const handler = handlers[`${method} ${name}`];
      if (!handler) return json(404, { detail: `no mock for ${method} ${url}` });
      const res = await handler(body);
      return json(res.status ?? 200, res.json);
    })
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function renderPage() {
  const view = render(<BotPage />);
  await screen.findByRole('switch', { name: 'Bot on' });
  return view;
}

function jump(label: string) {
  const nav = screen.getByRole('navigation', { name: 'Jump to a section' });
  fireEvent.click(within(nav).getByRole('button', { name: label }));
}

describe('BotPage', () => {
  it('leads with one effective state and its reasons, no bold', async () => {
    const { container } = await renderPage();
    expect(screen.getByRole('switch', { name: 'Bot on' })).toHaveAttribute('aria-checked', 'false');
    const now = screen.getByTestId('bot-effective');
    expect(now).toHaveTextContent('Right now: Off');
    const reasons = within(now).getByRole('list', { name: 'Why it is not answering' });
    expect(within(reasons).getByText('Master switch')).toBeInTheDocument();
    // Othex 1.2.0: the switch sits in the top row beside the state, and the off
    // explanation is said once (in the reasons), not again as a headline or hint.
    expect(
      within(screen.getByTestId('bot-now-row')).getByRole('switch', { name: 'Bot on' })
    ).toBeInTheDocument();
    // The state and the switch keep their natural width as flex basis, so on a
    // phone the switch wraps below instead of overlapping (flex-1 has a 0 basis).
    // Measured in Chromium at 320-430 px and 1280 px: no overlap.
    const state = screen.getByTestId('bot-now-state');
    expect(state.className).toContain('flex-[1_1_auto]');
    expect(state.className).not.toMatch(/(^|\s)flex-1(\s|$)/);
    expect(state.nextElementSibling?.className).toContain('flex-[0_1_auto]');
    expect(screen.getByTestId('bot-now-row').className).toContain('flex-wrap');
    expect(within(now).getAllByText(/never answers while this is off/)).toHaveLength(1);
    expect(now).not.toHaveTextContent('never sends anything while this is off');
    expect(screen.getByTestId('bot-state-tile')).toHaveTextContent('State');
    expect(screen.getByTestId('bot-state-tile')).toHaveTextContent('reason');
    expect(screen.getByTestId('bot-state-tile').className).toContain('min-h-14');
    // The hint is a whole sentence on every screen size (it was cut on desktop only).
    const stateHint = screen.getByTestId('bot-state-hint');
    expect(stateHint).toHaveTextContent(/reasons? below/);
    expect(stateHint.className).not.toMatch(/truncate|line-clamp/);
    expect(container.querySelector('[data-check="master"]')).toHaveAttribute('data-ok', 'false');
    expect(screen.getByTestId('bot-saved-summary')).toHaveTextContent(
      // The registry here is ping and status: only ping is on.
      'Saved settings: master off · 0 channels · DM allow-list · 1 command on'
    );
    // Summary tiles
    expect(container).toHaveTextContent('Answered today3');
    expect(container).toHaveTextContent('Skipped today1');
    // Jump chips for every section
    const nav = screen.getByRole('navigation', { name: 'Jump to a section' });
    expect(
      within(nav)
        .getAllByRole('button')
        .map((b) => b.textContent)
    ).toEqual(['Rules', 'Access', 'Limits', 'Quiet hours', 'LLM', 'Test', 'Activity']);
    expect(container.innerHTML).not.toMatch(/font-(semibold|bold|extrabold|black)/);
  });

  it('says plainly when the server has bots off', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ bots_disabled: 'env' }) },
    });
    const { container } = await renderPage();
    expect(container).toHaveTextContent(
      'Bots are switched off on this server (MESHCORE_DISABLE_BOTS). You can still change settings and run tests. Nothing is sent.'
    );
    expect(container.querySelector('[data-check="server"]')).toHaveAttribute('data-ok', 'false');
  });

  it('keeps the key path out of the page and shows only the key file status', async () => {
    const { container } = await renderPage();
    jump('LLM');
    expect(screen.getByTestId('key-file-status')).toHaveTextContent('Key file: missing');
    expect(screen.getByTestId('key-file-env')).toHaveTextContent('MESHCORE_OTHEX_BOT_KEY_FILE');
    expect(screen.queryByLabelText(/Key file/)).toBeNull();
    expect(container.querySelector('#bot-key-file')).toBeNull();
  });

  it('asks before turning the master switch on', async () => {
    await renderPage();
    fireEvent.click(screen.getByRole('switch', { name: 'Bot on' }));
    expect(await screen.findByText('Turn the bot on?')).toBeInTheDocument();
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Turn on' }));
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Bot on' })).toHaveAttribute('aria-checked', 'true')
    );
    expect(patches()).toEqual([{ enabled: true }]);
  });

  it('turning off needs no confirm', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings({ enabled: true }), status: status({ will_reply: true }) },
    });
    await renderPage();
    fireEvent.click(screen.getByRole('switch', { name: 'Bot on' }));
    await waitFor(() => expect(patches()).toEqual([{ enabled: false }]));
    expect(screen.queryByText('Turn the bot on?')).not.toBeInTheDocument();
  });

  it('switches save at once and say Saved', async () => {
    await renderPage();
    jump('Rules');
    expect(screen.getByText('Hashtag channel (anyone can join)')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: '#acme-test' }));
    await waitFor(() =>
      expect(patches()).toEqual([
        { channels: { [CHANNEL_KEY]: { enabled: true, limit_seconds: null } } },
      ])
    );
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: '#acme-test' })).toHaveAttribute(
      'aria-checked',
      'true'
    );
    // Admin commands are listed apart, typed with !
    expect(screen.getByText('Admin commands')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: '!status' })).toBeInTheDocument();
  });

  it('the games have one switch: each game row follows it and cannot be switched alone', async () => {
    const game = (name: string, usage: string, who = 'all') => ({
      name,
      usage,
      help: `${name} help.`,
      who,
      budget: 135,
      default_on: false,
      aliases: [],
      dm_only: who === 'admin',
      needs_prefix: true,
      group: 'games',
    });
    const base = status().commands;
    const registry = [
      ...base,
      game('games', '!games'),
      game('bj', '!bj <bet>'),
      game('coins', '!coins give|take|reset <name> [n]', 'admin'),
    ];
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ commands: registry }) },
    });
    handlers['PATCH settings'] = (body) => {
      const commands = (strip(body).commands ?? {}) as Record<string, boolean>;
      return {
        json: {
          settings: settings({ commands: { ...settings().commands, ...commands } }),
          status: status({ commands: registry }),
        },
      };
    };
    await renderPage();
    expect(screen.getByTestId('bot-saved-summary')).toHaveTextContent('1 command on');
    jump('Rules');
    expect(screen.getByText('Games')).toBeInTheDocument();
    const bj = screen.getByRole('switch', { name: '!bj <bet>' });
    const coins = screen.getByRole('switch', { name: '!coins give|take|reset <name> [n]' });
    expect(bj).toBeDisabled();
    expect(coins).toBeDisabled();
    expect(bj).toHaveAttribute('aria-checked', 'false');
    expect(screen.getAllByText(/Turned on and off with !games\./)).toHaveLength(2);
    fireEvent.click(screen.getByRole('switch', { name: '!games' }));
    await waitFor(() => expect(patches().map(strip)).toEqual([{ commands: { games: true } }]));
    await waitFor(() => expect(bj).toHaveAttribute('aria-checked', 'true'));
    expect(coins).toHaveAttribute('aria-checked', 'true');
    // The count is every command the games switch turned on.
    expect(screen.getByTestId('bot-saved-summary')).toHaveTextContent('4 commands on');
  });

  it('puts a switch back when its save fails', async () => {
    handlers['PATCH settings'] = () => ({ status: 409, json: { detail: 'read-only' } });
    await renderPage();
    jump('Rules');
    const dm = screen.getByRole('switch', { name: 'Direct messages' });
    fireEvent.click(dm);
    await screen.findByText(/listen-only right now/);
    expect(screen.getByRole('switch', { name: 'Direct messages' })).toHaveAttribute(
      'aria-checked',
      'true'
    );
  });

  it('typed fields wait for Save, and leaving with unsaved edits warns', async () => {
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    expect(screen.getByText('Not saved yet')).toBeInTheDocument();
    expect(patches()).toEqual([]);
    const ev = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved');
    const body = patches()[0];
    expect(Object.keys(body).sort()).toEqual(['limits', 'max_age_seconds']);
    expect((body.limits as Record<string, number>).global_seconds).toBe(20);
    const after = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(false);
  });

  it('Answer length is a character field with a gray hint, saved with the LLM settings', async () => {
    await renderPage();
    jump('LLM');
    const field = screen.getByLabelText('Answer length (characters)') as HTMLInputElement;
    expect(field.value).toBe('135');
    expect(field.min).toBe('40');
    expect(field.max).toBe('400');
    const hint = screen.getByText(/keeps an answer to one radio message/);
    expect(hint.className).toContain('text-muted-foreground');
    fireEvent.change(field, { target: { value: '100' } });
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved');
    const body = patches()[0] as { llm: { answer_max_chars: number; model: string } };
    expect(body.llm.answer_max_chars).toBe(100);
    expect(body.llm.model).toBe('opencode-go/deepseek-v4.1-flash');
  });

  it('Bot name sits under the intro with a gray hint and saves with the rules', async () => {
    await renderPage();
    jump('Rules');
    const field = screen.getByLabelText('Bot name') as HTMLInputElement;
    expect(field.value).toBe('Othex bot');
    expect(field.maxLength).toBe(20);
    const intro = screen.getByLabelText('Intro before the command list');
    expect(intro.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const hint = screen.getByText(/The name the bot gives when asked who it is/);
    expect(hint.className).toContain('text-muted-foreground');
    fireEvent.change(field, { target: { value: 'acme-bot' } });
    expect(patches()).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved');
    const body = patches()[0] as { label: string; old_labels?: string[] };
    expect(body.label).toBe('acme-bot');
    expect(body.old_labels).toBeUndefined();
  });

  it('a stale save opens a compare and Keep mine saves over the new revision', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ revision: 'r1' }) },
    });
    const theirs = settings({
      limits: { ...settings().limits, global_seconds: 30 },
    });
    let n = 0;
    handlers['PATCH settings'] = (body) => {
      n += 1;
      if (n === 1) {
        return {
          status: 409,
          json: {
            detail: {
              conflict: true,
              message: 'These settings were changed somewhere else since you opened them.',
              revision: 'r2',
              settings: theirs,
              status: status({ revision: 'r2' }),
              conflicts: [{ path: 'limits.global_seconds', base: 10, mine: 20, theirs: 30 }],
            },
          },
        };
      }
      return {
        json: { settings: { ...theirs, ...strip(body) }, status: status({ revision: 'r3' }) },
      };
    };
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Changed somewhere else')).toBeInTheDocument();
    const list = screen.getByTestId('bot-conflicts');
    expect(list).toHaveTextContent('Limit: global seconds');
    expect(list).toHaveTextContent('Yours20');
    expect(list).toHaveTextContent('Saved now30');
    const first = calls.filter((c) => c.method === 'PATCH')[0].body as Record<string, unknown>;
    expect(first._base_revision).toBe('r1');
    expect((first._base as { limits: { global_seconds: number } }).limits.global_seconds).toBe(10);

    fireEvent.click(screen.getByRole('button', { name: 'Keep mine' }));
    await waitFor(() => expect(patches()).toHaveLength(2));
    const second = calls.filter((c) => c.method === 'PATCH')[1].body as Record<string, unknown>;
    expect(second._base_revision).toBe('r2');
    expect((second.limits as Record<string, number>).global_seconds).toBe(20);
    await waitFor(() => expect(screen.queryByText('Changed somewhere else')).toBeNull());
  });

  it('Use saved takes the other value into the form', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ revision: 'r1' }) },
    });
    handlers['PATCH settings'] = () => ({
      status: 409,
      json: {
        detail: {
          conflict: true,
          message: 'changed',
          revision: 'r2',
          settings: settings({ limits: { ...settings().limits, global_seconds: 30 } }),
          status: status({ revision: 'r2' }),
          conflicts: [{ path: 'limits.global_seconds', base: 10, mine: 20, theirs: 30 }],
        },
      },
    });
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Use saved' }));
    await waitFor(() => expect(screen.getByLabelText('Global gap (seconds)')).toHaveValue(30));
    expect(screen.queryByText('Not saved yet')).toBeNull();
  });

  it('adds an allowed sender from contacts by name', async () => {
    await renderPage();
    jump('Access');
    const box = screen.getByRole('combobox', { name: 'Add an allowed sender' });
    fireEvent.change(box, { target: { value: 'ad' } });
    await screen.findByRole('option', { name: /Ada/ });
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(patches()).toEqual([{ dm_allow: [ADA] }]));
    expect(screen.getAllByTestId('picker-chip')[0]).toHaveTextContent('Ada');
  });

  it('confirms a new private channel key, then shares a QR with the key hidden until asked', async () => {
    const key = 'a1'.repeat(16);
    const link = `meshcore://channel/add?name=othex-bot&secret=${key}`;
    handlers['POST private-channel/generate'] = () => ({
      json: {
        settings: settings({
          private_channel: { name: 'othex-bot', key_hex: key },
          channels: { [key.toUpperCase()]: { enabled: true, limit_seconds: null } },
        }),
        status: status({
          private_channel: { name: 'othex-bot', key_hex: key, link, qr: null, qr_note: '' },
        }),
      },
    });
    await renderPage();
    jump('Access');
    fireEvent.click(screen.getByRole('button', { name: 'Generate key' }));
    expect(await screen.findByText('Make a new private channel key?')).toBeInTheDocument();
    expect(calls.some((c) => c.url.includes('generate'))).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Make new key' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Share (QR and link)' }));
    expect(await screen.findByTestId('bot-qr')).toBeInTheDocument();
    expect(screen.getByTestId('bot-pc-link')).toHaveTextContent('secret=••••••••');
    expect(screen.getByTestId('bot-pc-link')).not.toHaveTextContent(key);
    expect(screen.queryByTestId('bot-pc-key')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show key' }));
    expect(screen.getByTestId('bot-pc-key')).toHaveTextContent(key);
    expect(screen.getByRole('button', { name: 'Put on radio' })).toBeInTheDocument();
  });

  it('test chat shows the reply, byte meter, rule and limit, and never calls a send route', async () => {
    handlers['POST test'] = () => ({
      json: {
        decision: 'disabled',
        reason: 'master switch is off',
        command: 'ping',
        reply: 'pong | 2 hops | SNR 6.5 dB',
        parts: [{ text: 'pong | 2 hops | SNR 6.5 dB', bytes: 26 }],
        prefix_bytes: 0,
        llm: null,
        would_transmit: false,
        rule: 'Master switch off',
        limit: 'global 10 s',
        note: '',
        config: 'saved',
        where: 'DM',
      },
    });
    await renderPage();
    jump('Test');
    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    const result = await screen.findByTestId('test-result');
    expect(result).toHaveTextContent('Off: master switch is off. Not sent.');
    expect(result).toHaveTextContent('pong | 2 hops | SNR 6.5 dB');
    expect(result).toHaveTextContent('Test · not sent');
    expect(result).toHaveTextContent('Rule: Master switch off');
    expect(result).toHaveTextContent('Limits: global 10 s');
    expect(screen.getByTestId('byte-meter')).toHaveTextContent('26 of 155 bytes');
    const testCall = calls.find((c) => c.url.endsWith('/othex/bot/test'));
    expect(testCall?.body).toMatchObject({ text: 'ping', channel: '', use_llm: false, hops: 2 });
    expect(testCall?.body).not.toHaveProperty('settings');
    expect(calls.some((c) => c.url.includes('/api/messages'))).toBe(false);
  });

  it('Test model checks the unsaved model and shows OK or the provider error', async () => {
    const models: string[] = [];
    handlers['POST test-model'] = (body) => {
      const model = (body as { model: string }).model;
      models.push(model);
      return {
        json:
          model === 'acme/good'
            ? { model, ok: true, message: 'OK', reply: 'OK', tokens_in: 9, tokens_out: 1 }
            : {
                model,
                ok: false,
                message: 'HTTP 403: Model acme/denied is not allowed for this key',
                reply: '',
                tokens_in: 0,
                tokens_out: 0,
              },
      };
    };
    await renderPage();
    jump('LLM');
    const field = screen.getByLabelText('Model') as HTMLInputElement;
    expect(field.tagName).toBe('INPUT');
    fireEvent.change(field, { target: { value: 'acme/denied' } });
    jump('Test');
    fireEvent.click(screen.getByRole('button', { name: 'Test model' }));
    const check = screen.getByTestId('model-check');
    await within(check).findByText('Failed');
    expect(check).toHaveTextContent('HTTP 403: Model acme/denied is not allowed for this key');
    jump('LLM');
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'acme/good' } });
    jump('Test');
    fireEvent.click(screen.getByRole('button', { name: 'Test model' }));
    await within(screen.getByTestId('model-check')).findByText('OK');
    expect(models).toEqual(['acme/denied', 'acme/good']);
    expect(patches()).toEqual([]); // nothing saved
    expect(calls.some((c) => c.url.includes('/api/messages'))).toBe(false);
  });

  it('Operator name is an optional LLM field saved with the LLM settings', async () => {
    await renderPage();
    jump('LLM');
    fireEvent.change(screen.getByLabelText('Operator name'), { target: { value: 'Ada' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Saved');
    const body = patches()[0] as { llm: { operator_name: string } };
    expect(body.llm.operator_name).toBe('Ada');
  });

  it('runs a test on unsaved settings, and the LLM only when asked for that run', async () => {
    handlers['POST test'] = () => ({
      json: {
        decision: 'replied',
        reason: '',
        command: 'ping',
        reply: 'pong',
        parts: [{ text: 'pong', bytes: 4 }],
        prefix_bytes: 0,
        llm: null,
        would_transmit: false,
        config: 'draft',
      },
    });
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    jump('Test');
    fireEvent.click(screen.getByRole('switch', { name: 'Use the LLM for the next run' }));
    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    await screen.findByText('Unsaved settings');
    const body = calls.find((c) => c.url.endsWith('/othex/bot/test'))?.body as Record<
      string,
      unknown
    >;
    expect(body.use_llm).toBe(true);
    expect((body.settings as { limits: { global_seconds: number } }).limits.global_seconds).toBe(
      20
    );
    expect(body.settings).not.toHaveProperty('private_channel');
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Use the LLM for the next run' })).toHaveAttribute(
        'aria-checked',
        'false'
      )
    );
  });

  it('test chat shows the lookups an ask made and a lookup fallback', async () => {
    handlers['POST test'] = () => ({
      json: {
        decision: 'replied',
        reason: '',
        command: 'ask',
        reply: 'NYJ 14 @ MIA 20, 4:50 - 4th',
        parts: [{ text: 'NYJ 14 @ MIA 20, 4:50 - 4th', bytes: 27 }],
        prefix_bytes: 0,
        llm: {
          ok: false,
          error: 'timeout',
          tokens_in: 0,
          tokens_out: 0,
          cost: 0,
          lookup: ['scores', 'web_search'],
          fallback: 'lookup',
        },
        would_transmit: false,
        config: 'saved',
      },
    });
    await renderPage();
    jump('Test');
    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    const result = await screen.findByTestId('test-result');
    expect(result).toHaveTextContent('LLM: no answer (timeout)');
    expect(result).toHaveTextContent('Lookups: scores, web_search');
    expect(result).toHaveTextContent('Would use the best lookup result');
  });

  it('max tokens allows up to 2000 for thinking models', async () => {
    await renderPage();
    jump('LLM');
    const input = screen.getByLabelText('Max tokens per answer');
    expect(input).toHaveValue(1000);
    expect(input).toHaveAttribute('max', '2000');
  });

  it('explains a listen-only 409 calmly', async () => {
    handlers['POST test'] = () => ({
      status: 409,
      json: { detail: 'The radio is connected read-only (listen only).' },
    });
    await renderPage();
    jump('Test');
    fireEvent.click(screen.getByRole('button', { name: 'Try it' }));
    expect(
      await screen.findByText(/listen-only right now, so that is switched off\. Nothing was sent\./)
    ).toBeInTheDocument();
  });

  it('activity shows daily totals and log pills, and filters by kind on the server', async () => {
    handlers['GET log'] = () => ({
      json: {
        entries: [
          {
            id: 1,
            at: 1_800_000_000,
            test: false,
            where: '#acme-test',
            channel_id: '223e0a16',
            sender: 'Ada',
            sender_key: null,
            text: 'ping',
            command: 'ping',
            decision: 'rate-limited',
            reason: 'global limit (10 s)',
            note: '',
            parts: 0,
            llm: null,
            kind: 'skipped',
            rule: 'Global gap',
          },
        ],
        now: 1_800_000_000,
        kinds: [],
      },
    });
    const { container } = await renderPage();
    jump('Activity');
    expect(await screen.findByTestId('bot-daily')).toHaveTextContent('3 answered · 1 skipped');
    await waitFor(() => expect(container).toHaveTextContent('Rate-limited: global limit (10 s)'));
    expect(container.querySelector('[data-kind="skipped"]')).toHaveTextContent('Skipped');
    expect(screen.getByTestId('log-updated')).toHaveTextContent(/^Updated /);
    fireEvent.click(screen.getByRole('button', { name: 'Failed' }));
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes('/log?') && c.url.includes('kind=failed'))).toBe(true)
    );
  });

  it('quiet hours read as a summary with the time zone from the browser', async () => {
    handlers['GET settings'] = () => ({
      json: {
        settings: settings({ quiet: { enabled: true, start: '22:00', end: '07:00' } }),
        status: status({
          quiet: { active: false, next_change_at: 1_800_000_000 + 3 * 3600, next_quiet: true },
        }),
      },
    });
    await renderPage();
    jump('Quiet hours');
    expect(screen.getByTestId('bot-quiet-summary')).toHaveTextContent(
      'Quiet 22:00-07:00, starts in 3 h'
    );
    expect((screen.getByLabelText('Time zone') as HTMLInputElement).value).not.toBe('');
    // The browser fill-in alone is not an unsaved edit.
    expect(screen.queryByText('Not saved yet')).toBeNull();
  });
});

describe('BotPage edge cases', () => {
  it('rapid switch changes are saved one at a time, each on the last saved value', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ revision: 'r1' }) },
    });
    const held = deferred();
    let n = 0;
    handlers['PATCH settings'] = (body) => {
      n += 1;
      const reply = {
        json: { settings: settings(strip(body)), status: status({ revision: `r${n + 1}` }) },
      };
      if (n === 1) return held.promise.then(() => reply);
      return reply;
    };
    await renderPage();
    jump('Rules');
    const sw = () => screen.getByRole('switch', { name: 'Answer anyone by direct message' });
    fireEvent.click(sw()); // on
    fireEvent.click(sw()); // off again before the first answer
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(sw()).toHaveAttribute('aria-checked', 'false');
    held.release({ json: null });
    await waitFor(() => expect(patches()).toHaveLength(2));
    const [first, second] = patches();
    expect(first.dm_open).toBe(true);
    expect((first._base as { dm_open: boolean }).dm_open).toBe(false);
    expect(second.dm_open).toBe(false);
    expect((second._base as { dm_open: boolean }).dm_open).toBe(true); // the acked value
    await waitFor(() => expect(sw()).toHaveAttribute('aria-checked', 'false'));
  });

  it('Keep mine sends only my change over what is saved now', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ revision: 'r1' }) },
    });
    const theirs = settings({
      limits: { ...settings().limits, global_seconds: 40, per_user_seconds: 90 },
    });
    let n = 0;
    handlers['PATCH settings'] = (body) => {
      n += 1;
      if (n === 1) {
        return {
          status: 409,
          json: {
            detail: {
              conflict: true,
              message: 'changed',
              revision: 'r2',
              settings: theirs,
              status: status({ revision: 'r2' }),
              conflicts: [{ path: 'limits.global_seconds', base: 10, mine: 20, theirs: 40 }],
            },
          },
        };
      }
      return {
        json: { settings: { ...theirs, ...strip(body) }, status: status({ revision: 'r3' }) },
      };
    };
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Keep mine' }));
    await waitFor(() => expect(patches()).toHaveLength(2));
    const retry = patches()[1];
    const limits = retry.limits as Record<string, number>;
    const base = (retry._base as { limits: Record<string, number> }).limits;
    expect(retry._base_revision).toBe('r2');
    expect(limits.global_seconds).toBe(20);
    expect(limits.per_user_seconds).toBe(90); // the other device's change stays
    expect(base.global_seconds).toBe(40);
    expect(base.per_user_seconds).toBe(90);
  });

  it('an unrelated switch save does not move the base under a typed edit', async () => {
    handlers['GET settings'] = () => ({
      json: { settings: settings(), status: status({ revision: 'r1' }) },
    });
    const elsewhere = settings({ limits: { ...settings().limits, global_seconds: 40 } });
    let n = 0;
    handlers['PATCH settings'] = (body) => {
      n += 1;
      return {
        json: {
          settings: { ...elsewhere, ...strip(body) },
          status: status({ revision: `r${n + 1}` }),
        },
      };
    };
    await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '20' } });
    jump('Rules');
    fireEvent.change(screen.getByLabelText('Weather units'), { target: { value: 'metric' } });
    await waitFor(() => expect(patches()).toHaveLength(1));
    jump('Limits');
    expect(screen.getByLabelText('Global gap (seconds)')).toHaveValue(20);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches()).toHaveLength(2));
    const save = patches()[1];
    expect((save.limits as Record<string, number>).global_seconds).toBe(20);
    // Made on 10, not on the 40 saved elsewhere: the server sees the clash.
    expect((save._base as { limits: Record<string, number> }).limits.global_seconds).toBe(10);
  });

  it('a new private key drops the old channel from the form, even with an edit on it', async () => {
    const oldKey = 'a1'.repeat(16).toUpperCase();
    const newKey = 'c3'.repeat(16).toUpperCase();
    handlers['GET settings'] = () => ({
      json: {
        settings: settings({
          private_channel: { name: 'othex-bot', key_hex: oldKey },
          channels: { [oldKey]: { enabled: true, limit_seconds: null } },
        }),
        status: status({
          private_channel: { name: 'othex-bot', key_hex: oldKey, link: '', qr: null, qr_note: '' },
        }),
      },
    });
    handlers['POST private-channel/generate'] = () => ({
      json: {
        settings: settings({
          private_channel: { name: 'othex-bot', key_hex: newKey },
          channels: { [newKey]: { enabled: true, limit_seconds: null } },
        }),
        status: status({
          private_channel: { name: 'othex-bot', key_hex: newKey, link: '', qr: null, qr_note: '' },
        }),
      },
    });
    const { container } = await renderPage();
    jump('Rules');
    fireEvent.change(container.querySelector(`#gap-${oldKey}`) as HTMLInputElement, {
      target: { value: '60' },
    });
    expect(screen.getByText('Not saved yet')).toBeInTheDocument();
    jump('Access');
    fireEvent.click(screen.getByRole('button', { name: 'Generate new key' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Make new key' }));
    await screen.findByText('New private channel key made. Share the new link with your group.');
    jump('Rules');
    await waitFor(() => expect(container.querySelector(`#gap-${newKey}`)).not.toBeNull());
    expect(container.querySelector(`#gap-${oldKey}`)).toBeNull();
    expect(screen.queryByText('Not saved yet')).toBeNull();
    expect(container.innerHTML).not.toContain(oldKey.slice(0, 8));
  });

  it('a channel conflict names the channel and never shows its key', async () => {
    const key = 'a1'.repeat(16).toUpperCase();
    handlers['GET settings'] = () => ({
      json: {
        settings: settings({
          private_channel: { name: 'acme-club', key_hex: key },
          channels: { [key]: { enabled: true, limit_seconds: null } },
        }),
        status: status({ revision: 'r1' }),
      },
    });
    handlers['PATCH settings'] = () => ({
      status: 409,
      json: {
        detail: {
          conflict: true,
          message: 'changed',
          revision: 'r2',
          settings: settings({
            private_channel: { name: 'acme-club', key_hex: key },
            channels: { [key]: { enabled: true, limit_seconds: 90 } },
          }),
          status: status({ revision: 'r2' }),
          conflicts: [
            {
              path: `channels.${key}`,
              base: { enabled: true, limit_seconds: null },
              mine: { enabled: true, limit_seconds: 30 },
              theirs: { enabled: true, limit_seconds: 90 },
            },
          ],
        },
      },
    });
    const { container } = await renderPage();
    jump('Rules');
    fireEvent.change(container.querySelector(`#gap-${key}`) as HTMLInputElement, {
      target: { value: '30' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const list = await screen.findByTestId('bot-conflicts');
    expect(list).toHaveTextContent('Channel: acme-club');
    const dialog = screen.getByRole('dialog');
    expect(dialog.textContent?.toUpperCase()).not.toContain(key.slice(0, 8));
  });

  it('unsaved edits survive changing pages inside the app', async () => {
    const first = await renderPage();
    jump('Limits');
    fireEvent.change(screen.getByLabelText('Global gap (seconds)'), { target: { value: '25' } });
    first.unmount();
    await renderPage();
    expect(
      screen.getByText('Your unsaved bot changes are still here. Save or undo them.')
    ).toBeInTheDocument();
    jump('Limits');
    expect(screen.getByLabelText('Global gap (seconds)')).toHaveValue(25);
    fireEvent.click(screen.getByRole('button', { name: 'Undo changes' }));
    expect(screen.getByLabelText('Global gap (seconds)')).toHaveValue(10);
  });

  it('refreshes the effective state on its own', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let paused = false;
      handlers['GET settings'] = () => ({
        json: {
          settings: settings({ enabled: true, dm_open: true, paused }),
          status: status({ will_reply: !paused, paused: { active: paused, until: 0 } }),
        },
      });
      await renderPage();
      expect(screen.getByTestId('bot-effective')).toHaveTextContent('Right now: Answering');
      paused = true; // an admin sent !off by direct message
      await vi.advanceTimersByTimeAsync(30_000);
      await waitFor(() =>
        expect(screen.getByTestId('bot-effective')).not.toHaveTextContent('Right now: Answering')
      );
      expect(
        calls.filter((c) => c.method === 'GET' && c.url.includes('/bot/settings'))
      ).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('turning quiet hours on saves the browser time zone when none is saved', async () => {
    await renderPage();
    jump('Quiet hours');
    const zone = (screen.getByLabelText('Time zone') as HTMLInputElement).value;
    expect(zone).not.toBe('');
    fireEvent.click(screen.getByRole('switch', { name: 'Quiet hours' }));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(strip(patches()[0])).toEqual({ quiet: { enabled: true }, timezone: zone });
  });

  it('a filled-in time zone can be saved on its own', async () => {
    handlers['GET settings'] = () => ({
      json: {
        settings: settings({ quiet: { enabled: true, start: '22:00', end: '07:00' } }),
        status: status(),
      },
    });
    await renderPage();
    jump('Quiet hours');
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect((patches()[0] as { timezone: string }).timezone).not.toBe('');
  });

  it('older activity for an old filter is dropped, and nothing shows twice', async () => {
    const entry = (id: number, kind: string) => ({
      id,
      at: 1_800_000_000,
      test: false,
      where: '#acme-test',
      channel_id: '223e0a16',
      sender: `Sender ${id}`,
      sender_key: null,
      text: 'ping',
      command: 'ping',
      decision: kind === 'failed' ? 'failed' : 'replied',
      reason: '',
      note: '',
      parts: 1,
      llm: null,
      kind,
      rule: '',
    });
    const page = Array.from({ length: 100 }, (_, i) => entry(200 - i, 'answered')).reverse();
    const held = deferred();
    handlers['GET log'] = () => {
      const url = calls[calls.length - 1].url;
      if (url.includes('before=')) return held.promise;
      if (url.includes('kind=failed')) {
        return { json: { entries: [entry(150, 'failed')], now: 1_800_000_000, kinds: [] } };
      }
      return { json: { entries: page, now: 1_800_000_000, kinds: [] } };
    };
    const { container } = await renderPage();
    jump('Activity');
    fireEvent.click(await screen.findByRole('button', { name: 'Show older' }));
    fireEvent.click(screen.getByRole('button', { name: 'Show older' })); // a second tap waits
    fireEvent.click(screen.getByRole('button', { name: 'Failed' }));
    await waitFor(() => expect(container).toHaveTextContent('Sender 150'));
    held.release({
      json: {
        entries: [entry(50, 'answered'), entry(51, 'answered')],
        now: 1_800_000_000,
        kinds: [],
      },
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(container).not.toHaveTextContent('Sender 50');
    expect(container).not.toHaveTextContent('Sender 199');
    expect(calls.filter((c) => c.url.includes('before='))).toHaveLength(1);
  });

  it('refuses a private channel name too long for a radio slot', async () => {
    await renderPage();
    jump('Access');
    const name = screen.getByLabelText('Channel name');
    fireEvent.change(name, { target: { value: 'é'.repeat(16) } });
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Too long for a radio slot: 32 of 31 bytes'
    );
    expect(screen.getByRole('button', { name: 'Generate key' })).toBeDisabled();
    fireEvent.change(name, { target: { value: 'é'.repeat(15) } });
    expect(screen.getByRole('button', { name: 'Generate key' })).toBeEnabled();
  });
});

describe('bot api helpers', () => {
  it('parses lists and words a 409 calmly', () => {
    expect(parseList(' a1b2 , C3\n\na1b2\n')).toEqual(['a1b2', 'C3']);
    expect(friendlyError(new BotApiError(409, 'read-only'))).toMatch(/listen-only/);
    expect(friendlyError(new BotApiError(400, 'quiet.start: bad'))).toBe('quiet.start: bad');
  });
});
