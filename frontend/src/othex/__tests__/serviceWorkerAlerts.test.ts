// The service worker's message alerts (frontend/public/sw.js).
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const SW_SOURCE = readFileSync(resolve(__dirname, '../../../public/sw.js'), 'utf8');
const SCOPE = 'https://mesh.example.test/';

interface Shown {
  title: string;
  options: NotificationOptions & {
    renotify?: boolean;
    vibrate?: number[];
    data?: Record<string, unknown>;
  };
}

function loadWorker(windows: { url: string; focused: boolean; visibilityState: string }[]) {
  const listeners: Record<string, (event: unknown) => void> = {};
  const shown: Shown[] = [];
  const self = {
    addEventListener: (type: string, fn: (event: unknown) => void) => {
      listeners[type] = fn;
    },
    clients: { matchAll: vi.fn(async () => windows), claim: vi.fn(), openWindow: vi.fn() },
    registration: {
      scope: SCOPE,
      showNotification: vi.fn(async (title: string, options: Shown['options']) => {
        shown.push({ title, options });
      }),
      getNotifications: vi.fn(async ({ tag }: { tag: string }) =>
        shown
          .filter((n) => n.options.tag === tag)
          .slice(-1)
          .map((n) => ({ data: n.options.data }))
      ),
    },
    skipWaiting: vi.fn(),
  };
  new Function('self', 'clients', SW_SOURCE)(self, self.clients);

  const push = async (payload: Record<string, unknown>) => {
    let done: Promise<unknown> = Promise.resolve();
    listeners.push({
      data: { json: () => payload, text: () => JSON.stringify(payload) },
      waitUntil: (p: Promise<unknown>) => {
        done = p;
      },
    });
    await done;
  };
  return { push, shown, listeners, self };
}

const DM = {
  title: 'Message from Bob',
  body: 'hi',
  tag: 'meshcore-contact-bb',
  url_hash: '#contact/bb',
  kind: 'dm',
};
const CHAN = {
  title: '#test',
  body: 'Alice: hi',
  tag: 'meshcore-channel-aa',
  url_hash: '#channel/aa',
  kind: 'channel',
};

describe('service worker alerts', () => {
  beforeEach(() => {
    vi.useRealTimers();
  });

  it('shows a sounding notification while the app is closed', async () => {
    const sw = loadWorker([]);
    await sw.push(DM);
    expect(sw.shown).toHaveLength(1);
    expect(sw.shown[0].title).toBe('Message from Bob');
    expect(sw.shown[0].options.silent).toBe(false);
    expect(sw.shown[0].options.vibrate).toEqual([120, 80, 120]);
    expect(sw.shown[0].options.data).toMatchObject({ url_hash: '#contact/bb', kind: 'dm' });
  });

  it('shows nothing while the app is on screen and in use (the page chimes)', async () => {
    const sw = loadWorker([
      { url: `${SCOPE}#channel/aa`, focused: true, visibilityState: 'visible' },
    ]);
    await sw.push(DM);
    expect(sw.shown).toHaveLength(0);
  });

  it('shows a silent notification when the app is visible but another window is in use', async () => {
    const sw = loadWorker([{ url: SCOPE, focused: false, visibilityState: 'visible' }]);
    await sw.push(CHAN);
    expect(sw.shown).toHaveLength(1);
    expect(sw.shown[0].options.silent).toBe(true);
    expect(sw.shown[0].options.vibrate).toBeUndefined();
    expect(sw.shown[0].options.renotify).toBe(false);
  });

  it('sounds in a background tab or a closed app', async () => {
    const sw = loadWorker([{ url: SCOPE, focused: false, visibilityState: 'hidden' }]);
    await sw.push(CHAN);
    expect(sw.shown[0].options.silent).toBe(false);
  });

  it('a new message in the same conversation sounds again, but not for every chatter', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(1_000_000);
    const sw = loadWorker([]);
    await sw.push(CHAN);
    vi.setSystemTime(1_005_000);
    await sw.push(CHAN);
    expect(sw.shown[1].options).toMatchObject({ silent: true, renotify: false });
    vi.setSystemTime(1_021_000);
    await sw.push(CHAN);
    expect(sw.shown[2].options).toMatchObject({ silent: false, renotify: true });

    await sw.push(DM);
    vi.setSystemTime(1_025_000);
    await sw.push(DM);
    expect(sw.shown[4].options).toMatchObject({ silent: false, renotify: true });
  });

  it('two pushes for one conversation at the same moment sound once', async () => {
    const sw = loadWorker([]);
    await Promise.all([sw.push(DM), sw.push(DM)]);
    expect(sw.shown).toHaveLength(2);
    expect(sw.shown.filter((n) => n.options.silent === false)).toHaveLength(1);
  });

  it('test alerts always show, and upstream pushes keep their old look', async () => {
    const sw = loadWorker([{ url: SCOPE, focused: true, visibilityState: 'visible' }]);
    await sw.push({
      title: 'Othex Mesh',
      body: 'Alerts work on this device.',
      tag: 'othex-test',
      kind: 'test',
    });
    await sw.push({ title: 'Test', body: 'upstream test' });
    expect(sw.shown.map((n) => n.title)).toEqual(['Othex Mesh', 'Test']);
    expect(sw.shown[1].options.silent).toBeUndefined();
  });

  it('never shows a channel key: tags and links carry its ref, and a click opens the ref', async () => {
    const key = '8B3387E9C5CDEA6AC9E5EDBAA115CD72';
    const ref = 'ref-' + createHash('sha256').update(key).digest('hex').slice(0, 8);
    const sw = loadWorker([]);
    // an older server that still sends the key, in lower case
    await sw.push({
      ...CHAN,
      tag: `meshcore-channel-${key.toLowerCase()}`,
      url_hash: `#channel/${key.toLowerCase()}`,
    });
    await sw.push({
      title: 'Test',
      body: 'x',
      tag: `meshcore-channel-${key}`,
      url_hash: `#channel/${key}`,
    });
    for (const n of sw.shown) {
      expect(JSON.stringify(n)).not.toMatch(new RegExp(key, 'i'));
      expect(n.options.tag).toBe(`meshcore-channel-${ref}`);
      expect(n.options.data?.url_hash).toBe(`#channel/${ref}`);
    }
    // A contact's public key is not a secret and stays.
    const pub = 'bb'.repeat(32);
    await sw.push({ ...DM, tag: `meshcore-contact-${pub}`, url_hash: `#contact/${pub}` });
    expect(sw.shown[2].options.data?.url_hash).toBe(`#contact/${pub}`);

    let clicked: Promise<unknown> = Promise.resolve();
    sw.listeners.notificationclick({
      notification: { close: vi.fn(), data: sw.shown[0].options.data },
      waitUntil: (p: Promise<unknown>) => {
        clicked = p;
      },
    });
    await clicked;
    expect(sw.self.clients.openWindow).toHaveBeenCalledWith(`${SCOPE}#channel/${ref}`);
  });
});
