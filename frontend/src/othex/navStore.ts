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
  setRoute(route);
  const hash = othexHash(route);
  if (window.location.hash !== hash) window.history.pushState(null, '', hash);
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
