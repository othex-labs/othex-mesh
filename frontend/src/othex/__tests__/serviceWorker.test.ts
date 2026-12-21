import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { runInNewContext } from 'node:vm';
import { describe, expect, it, vi } from 'vitest';

/** Othex: public/sw.js keeps only the app shell and shows an offline screen. */

const SCOPE = 'https://mesh.example/';
const SW_SOURCE = readFileSync(resolve(__dirname, '../../../public/sw.js'), 'utf8');

type Handler = (event: Record<string, unknown>) => void;

function loadWorker(
  fetchImpl: (input: unknown, init?: unknown) => Promise<Response>,
  cachesOverride?: Record<string, unknown>
) {
  const handlers: Record<string, Handler> = {};
  const stores = new Map<string, Map<string, Response>>();
  const caches = cachesOverride ?? {
    keys: async () => [...stores.keys()],
    open: async (name: string) => {
      if (!stores.has(name)) stores.set(name, new Map());
      const store = stores.get(name)!;
      return {
        put: async (req: unknown, res: Response) => {
          store.set(typeof req === 'string' ? req : (req as Request).url, res);
        },
        match: async (req: unknown) =>
          store.get(typeof req === 'string' ? req : (req as Request).url)?.clone(),
      };
    },
    delete: async (name: string) => stores.delete(name),
  };
  const self = {
    registration: { scope: SCOPE },
    addEventListener: (type: string, fn: Handler) => {
      handlers[type] = fn;
    },
    skipWaiting: vi.fn(),
    clients: { claim: vi.fn() },
  };
  runInNewContext(SW_SOURCE, {
    self,
    caches,
    fetch: fetchImpl,
    Response,
    Promise,
    Set,
    Map,
    Math,
    console,
  });
  return { handlers, stores };
}

function fetchEvent(url: string, mode = 'cors') {
  let responded: Promise<Response> | null = null;
  const waits: Promise<unknown>[] = [];
  const event = {
    request: { url, method: 'GET', mode },
    respondWith: (p: Promise<Response>) => {
      responded = p;
    },
    waitUntil: (p: Promise<unknown>) => waits.push(p),
  };
  return { event, responded: () => responded, waits };
}

const INDEX =
  '<script type="module" src="./assets/index-abc123.js"></script><link rel="stylesheet" href="./assets/index-def456.css">';

describe('service worker', () => {
  it('leaves the API and live updates to the network', () => {
    const { handlers } = loadWorker(vi.fn());
    for (const url of [`${SCOPE}api/messages?limit=50`, `${SCOPE}api/ws`, `${SCOPE}api/contacts`]) {
      const f = fetchEvent(url);
      handlers.fetch(f.event);
      expect(f.responded()).toBeNull();
    }
  });

  it('shows the offline screen with Retry when the server cannot be reached', async () => {
    const { handlers } = loadWorker(vi.fn().mockRejectedValue(new TypeError('offline')));
    const f = fetchEvent(SCOPE, 'navigate');
    handlers.fetch(f.event);
    const res = await f.responded()!;
    expect(res.status).toBe(503);
    const html = await res.text();
    expect(html).toContain("Can't reach the server");
    expect(html).toContain('>Retry</button>');
    expect(html).toContain('othex-last-online');
  });

  it('treats a gateway error as offline too', async () => {
    const { handlers } = loadWorker(vi.fn().mockResolvedValue(new Response('', { status: 502 })));
    const f = fetchEvent(SCOPE, 'navigate');
    handlers.fetch(f.event);
    expect((await f.responded()!).status).toBe(503);
  });

  it('keeps the built files in a cache named after the build and drops older ones', async () => {
    const fetchMock = vi.fn(async (input: unknown) => {
      const url = typeof input === 'string' ? input : (input as { url: string }).url;
      if (url === SCOPE) return new Response(INDEX, { headers: { 'Content-Type': 'text/html' } });
      return new Response(`body of ${url}`);
    });
    const { handlers, stores } = loadWorker(fetchMock);
    stores.set('othex-shell-old', new Map());

    const f = fetchEvent(SCOPE, 'navigate');
    handlers.fetch(f.event);
    expect((await f.responded()!).status).toBe(200);
    await Promise.all(f.waits);

    const names = [...stores.keys()];
    expect(names).toHaveLength(1);
    expect(names[0]).toMatch(/^othex-shell-/);
    const kept = [...stores.get(names[0])!.keys()].sort();
    expect(kept).toEqual(
      [
        `${SCOPE}assets/index-abc123.js`,
        `${SCOPE}assets/index-def456.css`,
        `${SCOPE}favicon-96x96.png`,
        `${SCOPE}favicon.svg`,
      ].sort()
    );
    // The page itself is never stored.
    expect(kept).not.toContain(SCOPE);

    // A built file now comes from the cache.
    fetchMock.mockClear();
    const a = fetchEvent(`${SCOPE}assets/index-abc123.js`);
    handlers.fetch(a.event);
    expect(await (await a.responded()!).text()).toBe(`body of ${SCOPE}assets/index-abc123.js`);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('treats a cache that fails as a miss and still loads built files from the network', async () => {
    const url = `${SCOPE}assets/index-abc123.js`;
    const fetchMock = vi.fn(async () => new Response('from network'));
    const broken = new Error('storage evicted');
    const cases: Record<string, unknown>[] = [
      // caches.keys() rejects
      { keys: () => Promise.reject(broken), open: vi.fn(), delete: vi.fn() },
      // the cache opens, but match() rejects
      {
        keys: async () => ['othex-shell-x'],
        open: async () => ({ match: () => Promise.reject(broken), put: vi.fn() }),
        delete: vi.fn(),
      },
      // open() rejects
      { keys: async () => ['othex-shell-x'], open: () => Promise.reject(broken), delete: vi.fn() },
      // a miss, then put() throws at once
      {
        keys: async () => ['othex-shell-x'],
        open: async () => ({
          match: async () => undefined,
          put: () => {
            throw broken;
          },
        }),
        delete: vi.fn(),
      },
    ];
    for (const caches of cases) {
      fetchMock.mockClear();
      const { handlers } = loadWorker(fetchMock, caches);
      const f = fetchEvent(url);
      handlers.fetch(f.event);
      const res = await f.responded()!;
      expect(await res.text()).toBe('from network');
      expect(fetchMock).toHaveBeenCalledTimes(1);
    }
  });
});
