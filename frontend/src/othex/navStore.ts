import { useSyncExternalStore } from 'react';

/**
 * Othex page routing on top of the core app's hash router.
 *
 * Othex pages live at `#othex/<page>[/<arg>]`. The core app keeps the hash in sync
 * with history.pushState/replaceState, which never fire `hashchange`, so we
 * patch both once and listen for every location change:
 *
 *  - an `#othex/...` hash opens that page;
 *  - a push or back/forward to any other hash closes the Othex page (the user
 *    went to a conversation or to settings);
 *  - a replace to a conversation hash while an Othex page shows (the core app's
 *    startup fallback, label refresh) puts our hash back: the page owns the
 *    address bar until the user leaves it.
 */

export const OTHEX_PAGES = [
  'network',
  'nodes',
  'node',
  'radio',
  'radios',
  'bot',
  'credits',
] as const;
export type OthexPageId = (typeof OTHEX_PAGES)[number];

export interface OthexRoute {
  page: OthexPageId;
  arg?: string;
}

const PAGE_SET = new Set<string>(OTHEX_PAGES);
const CONVERSATION_HASH = /^#(channel|contact|map|raw|visualizer|search|trace)(\/|$)|^#?$/;

export function parseOthexHash(hash: string): OthexRoute | null {
  const h = hash.startsWith('#') ? hash.slice(1) : hash;
  if (!h.startsWith('othex/')) return null;
  const [page, ...rest] = h.slice('othex/'.length).split('/');
  if (!PAGE_SET.has(page)) return null;
  let arg: string | undefined;
  if (rest.length && rest.join('/')) {
    try {
      arg = decodeURIComponent(rest.join('/'));
    } catch {
      arg = undefined;
    }
  }
  if (page === 'node') return arg ? { page: 'node', arg } : { page: 'nodes' };
  // Radio controls of one radio in the profile, by its id
  if (page === 'radio' && arg && /^[1-9]\d*$/.test(arg)) return { page: 'radio', arg };
  return { page: page as OthexPageId };
}

export function othexHash(route: OthexRoute): string {
  return `#othex/${route.page}${route.arg ? `/${encodeURIComponent(route.arg)}` : ''}`;
}

function sameRoute(a: OthexRoute | null, b: OthexRoute | null): boolean {
  return a === b || (!!a && !!b && a.page === b.page && a.arg === b.arg);
}

let current: OthexRoute | null =
  typeof window !== 'undefined' ? parseOthexHash(window.location.hash) : null;
const listeners = new Set<() => void>();

function setRoute(route: OthexRoute | null) {
  if (sameRoute(route, current)) return;
  current = route;
  listeners.forEach((l) => l());
}

export function getOthexRoute(): OthexRoute | null {
  return current;
}

export function subscribeOthexRoute(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useOthexRoute(): OthexRoute | null {
  return useSyncExternalStore(subscribeOthexRoute, getOthexRoute, () => null);
}

/**
 * Is the core chat pane on screen? AppShell hides it while an Othex page or
 * settings shows; the active conversation then must not count as being read.
 */
export function isConversationPaneVisible(
  route: OthexRoute | null,
  showSettings: boolean
): boolean {
  return route === null && !showSettings;
}

export function useConversationPaneVisible(showSettings: boolean): boolean {
  return isConversationPaneVisible(useOthexRoute(), showSettings);
}

let rawPush: History['pushState'] | null = null;
let rawReplace: History['replaceState'] | null = null;
let pendingAfterPop: (() => void) | null = null;

function onLocation(kind: 'push' | 'replace' | 'pop') {
  if (kind === 'pop' && pendingAfterPop) {
    const run = pendingAfterPop;
    pendingAfterPop = null;
    run();
    return;
  }
  const hash = window.location.hash;
  const route = parseOthexHash(hash);
  if (route) {
    setRoute(route);
    return;
  }
  if (!current) return;
  if (kind === 'replace' && CONVERSATION_HASH.test(hash) && rawReplace) {
    rawReplace.call(window.history, window.history.state, '', othexHash(current));
    return;
  }
  setRoute(null);
}

/** Patch history once. Safe to call on every render. */
export function installHistoryBridge(): void {
  if (rawPush || typeof window === 'undefined') return;
  const history = window.history;
  rawPush = history.pushState;
  rawReplace = history.replaceState;
  const push = rawPush;
  const replace = rawReplace;
  history.pushState = function (data: unknown, unused: string, url?: string | URL | null) {
    push.call(history, data, unused, url);
    onLocation('push');
  };
  history.replaceState = function (data: unknown, unused: string, url?: string | URL | null) {
    replace.call(history, data, unused, url);
    onLocation('replace');
  };
  window.addEventListener('popstate', () => onLocation('pop'));
  window.addEventListener('hashchange', () => onLocation('pop'));
  current = parseOthexHash(window.location.hash) ?? current;
}

/** Test helper: drop the patch and the route. */
export function resetOthexNavForTests(): void {
  if (rawPush && rawReplace) {
    window.history.pushState = rawPush;
    window.history.replaceState = rawReplace;
  }
  rawPush = null;
  rawReplace = null;
  pendingAfterPop = null;
  current = null;
  listeners.clear();
}

export function openOthexPage(route: OthexRoute): void {
  if (route.page === 'node' && route.arg) {
    openNodePage(route.arg);
    return;
  }
  setRoute(route);
  const hash = othexHash(route);
  if (window.location.hash !== hash) window.history.pushState(null, '', hash);
}

/**
 * Where a node page was opened from, so it can offer "Back to map" instead of
 * always "All nodes". Kept in the history entry's state: `steps` counts the
 * node pages opened in a row, and going back that many entries lands on the
 * origin exactly as it was (map focus, directory filter and scroll).
 */
export const NODE_ORIGINS = [
  'nodes',
  'network',
  'map',
  'packets',
  'chat',
  'visualizer',
  'search',
  'trace',
  'radio',
  'radios',
  'repeater',
  'bot',
  'settings',
  'other',
] as const;
export type NodeOriginId = (typeof NODE_ORIGINS)[number];

export interface NodeOrigin {
  from: NodeOriginId;
  steps: number;
}

const ORIGIN_SET = new Set<string>(NODE_ORIGINS);

const BACK_LABEL: Record<NodeOriginId, string> = {
  nodes: 'All nodes',
  network: 'Back to Network',
  map: 'Back to map',
  packets: 'Back to packets',
  chat: 'Back to chat',
  visualizer: 'Back to visualizer',
  search: 'Back to search',
  trace: 'Back to trace',
  radio: 'Back to radio',
  radios: 'Back to My radios',
  repeater: 'Back to repeater',
  bot: 'Back to bot',
  settings: 'Back to settings',
  other: 'Back',
};

/** Guess the origin from the hash being left. */
export function nodeOriginFromHash(hash: string): NodeOriginId {
  const route = parseOthexHash(hash);
  if (route) {
    if (route.page === 'nodes' || route.page === 'node') return 'nodes';
    if (route.page === 'network' || route.page === 'radio' || route.page === 'radios') {
      return route.page;
    }
    if (route.page === 'bot') return 'bot';
    return 'other';
  }
  const h = hash.replace(/^#/, '');
  const head = h.split('/')[0];
  if (head === 'map') return 'map';
  if (head === 'raw') return 'packets';
  if (head === 'channel' || head === 'contact') return 'chat';
  if (head === 'visualizer' || head === 'search' || head === 'trace' || head === 'settings') {
    return head;
  }
  return h ? 'other' : 'nodes';
}

function readOrigin(state: unknown): NodeOrigin | null {
  if (!state || typeof state !== 'object') return null;
  const o = (state as { othexNodeFrom?: unknown }).othexNodeFrom;
  if (!o || typeof o !== 'object') return null;
  const { from, steps } = o as { from?: unknown; steps?: unknown };
  if (typeof from !== 'string' || !ORIGIN_SET.has(from)) return null;
  if (typeof steps !== 'number' || !Number.isInteger(steps) || steps < 1 || steps > 500) {
    return null;
  }
  return { from: from as NodeOriginId, steps };
}

/** The origin of the node page on screen; null for a deep link or reload without one. */
export function getNodeOrigin(): NodeOrigin | null {
  if (typeof window === 'undefined') return null;
  return readOrigin(window.history.state);
}

export function nodeBackLabel(origin: NodeOrigin | null): string {
  return origin ? BACK_LABEL[origin.from] : BACK_LABEL.nodes;
}

/**
 * Open a node page. `from` names the origin when the hash can't tell (a
 * repeater dashboard lives on a contact hash); otherwise it is read from the
 * hash being left. Node-to-node hops keep the first origin.
 */
export function openNodePage(publicKey: string, from?: NodeOriginId): void {
  const route: OthexRoute = { page: 'node', arg: publicKey.toLowerCase() };
  const hash = othexHash(route);
  if (window.location.hash === hash) {
    setRoute(route);
    return;
  }
  const here = current?.page === 'node' ? getNodeOrigin() : null;
  // A node opened from a deep-linked node page has no origin to go back to.
  const origin: NodeOrigin | null = here
    ? { from: here.from, steps: here.steps + 1 }
    : current?.page === 'node'
      ? null
      : { from: from ?? nodeOriginFromHash(window.location.hash), steps: 1 };
  // State first, so a page rendering for this route already reads its origin.
  window.history.pushState(origin ? { othexNodeFrom: origin } : null, '', hash);
  setRoute(route);
}

/** The node page's back action: return to the origin, else open the directory. */
export function leaveNodePage(origin: NodeOrigin | null = getNodeOrigin()): void {
  if (origin) {
    window.history.go(-origin.steps);
    return;
  }
  openOthexPage({ page: 'nodes' });
}

/** Close the Othex page; optionally push the hash of where the user goes next. */
export function leaveOthexPage(nextHash?: string): void {
  setRoute(null);
  if (nextHash && window.location.hash !== nextHash) {
    window.history.pushState(null, '', nextHash);
  }
}

/**
 * Core closes settings with history.back(), which lands asynchronously.
 * Run `action` once that pop arrives (or after a short wait if it never does).
 */
export function afterSettingsClose(closeSettings: () => void, action: () => void): void {
  pendingAfterPop = action;
  closeSettings();
  window.setTimeout(() => {
    if (pendingAfterPop === action) {
      pendingAfterPop = null;
      action();
    }
  }, 400);
}
