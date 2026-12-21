// Othex: send the browser back to the login page when the server session ends.
// The server closes live websockets with 4401 when a session expires, is
// signed out, or the password changes. A refused handshake shows up as a plain
// close, so after one we ask the server whether we are still signed in.
// Paths are relative, like the rest of the app, so a URL prefix keeps working.

import { LOGIN_PATH } from './apiErrors';
import { hideChannelKeys } from './channelRef';

export const SESSION_ENDED_CODE = 4401;
export const HEALTH_PATH = './api/health';
export const LOGOUT_PATH = './api/othex/logout';
export const SESSION_PATH = './api/othex/session';

export function loginUrl(loc: Pick<Location, 'pathname' | 'search' | 'hash'> = window.location) {
  // Channel keys are secrets: the link back names the channel by its ref instead.
  const next = hideChannelKeys(`${loc.pathname}${loc.search}${loc.hash}`) || '/';
  return `${LOGIN_PATH}?next=${encodeURIComponent(next)}`;
}

export function goToLogin(): void {
  window.location.assign(loginUrl());
}

/** True when the server says this browser has no valid session. */
export async function sessionEnded(fetchImpl: typeof fetch = fetch): Promise<boolean> {
  try {
    const res = await fetchImpl(HEALTH_PATH, { redirect: 'manual', cache: 'no-store' });
    return res.status === 401 || res.type === 'opaqueredirect';
  } catch {
    return false; // network down: keep retrying, not a sign-out
  }
}

/** Called from the websocket close handler. Returns true when it navigated away. */
export async function handleSocketClose(
  code: number | undefined,
  fetchImpl: typeof fetch = fetch,
  navigate: () => void = goToLogin
): Promise<boolean> {
  if (code === SESSION_ENDED_CODE || (await sessionEnded(fetchImpl))) {
    navigate();
    return true;
  }
  return false;
}

let loginEnabledCache: Promise<boolean> | null = null;

/** True when password login is on (so "Sign out" makes sense). Asked once. */
export function loginEnabled(fetchImpl: typeof fetch = fetch): Promise<boolean> {
  if (!loginEnabledCache) {
    loginEnabledCache = (async () => {
      try {
        const res = await fetchImpl(SESSION_PATH, { cache: 'no-store' });
        if (!res.ok) return false;
        const body = (await res.json()) as { login?: unknown };
        return body?.login === true;
      } catch {
        loginEnabledCache = null; // offline: ask again next time
        return false;
      }
    })();
  }
  return loginEnabledCache;
}

/**
 * Sign out on the server, then show the login page. Returns false (and stays)
 * only when the server could not be reached, since the cookie is still set.
 */
export async function signOut(
  fetchImpl: typeof fetch = fetch,
  navigate: () => void = goToLogin
): Promise<boolean> {
  try {
    await fetchImpl(LOGOUT_PATH, {
      method: 'POST',
      headers: { accept: 'application/json' },
      cache: 'no-store',
    });
  } catch {
    return false;
  }
  navigate();
  return true;
}

/** Test helper. */
export function resetSessionStateForTests(): void {
  loginEnabledCache = null;
}
