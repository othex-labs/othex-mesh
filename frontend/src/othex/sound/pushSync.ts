// Othex: this device's alerts for a closed app (Web Push).
//
// The server sends a push for DMs, mentions and (in mode "all") channel
// messages, following each device's own rules: the mode and muted
// conversations from Settings > Sounds and alerts. This module keeps those
// rules on the server in step with the settings on this device, and knows when
// a system notification (with its own sound) will cover a message, so the page
// does not chime as well.

import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';

import { usePush } from '../../contexts/PushSubscriptionContext';
import type { Message } from '../../types';
import { messageStateKey, wantsAlert, type AlertKind } from './policy';
import { getSoundPrefs, useSoundPrefs, type SoundMode } from './prefs';

export const DEVICE_RULES_URL = './api/othex/alerts/device';
export const TEST_ALERT_URL = './api/othex/alerts/test';

const SAVE_DELAY_MS = 400;
const RETRY_MS = [15_000, 60_000, 300_000];

export interface RulesSyncState {
  /** Push endpoint whose rules the server has. */
  endpoint: string | null;
  /** The rules the server has for it (see rulesKey). */
  rulesKey: string | null;
  /** Last save error, in words for the settings page. */
  error: string | null;
}

let syncState: RulesSyncState = { endpoint: null, rulesKey: null, error: null };
const listeners = new Set<() => void>();

function setSyncState(next: RulesSyncState) {
  syncState = next;
  for (const listener of listeners) listener();
}

export function getRulesSyncState(): RulesSyncState {
  return syncState;
}

export function useRulesSyncState(): RulesSyncState {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getRulesSyncState,
    getRulesSyncState
  );
}

export function rulesKey(mode: SoundMode, muted: readonly string[]): string {
  return JSON.stringify([mode, [...muted].sort()]);
}

async function errorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === 'string' && body.detail) return body.detail;
  } catch {
    // not JSON
  }
  return fallback;
}

// Saves go out one at a time, so an older save can never land after a newer one.
let saving: Promise<unknown> = Promise.resolve();

/** Save this device's rules on the server. Throws an Error with plain words. */
export function saveDeviceRules(
  endpoint: string,
  mode: SoundMode,
  muted: readonly string[],
  options: { keepalive?: boolean } = {}
): Promise<void> {
  const run = async () => {
    const res = await fetch(DEVICE_RULES_URL, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ endpoint, mode, muted }),
      // keepalive: the save still goes out when the app is closing
      keepalive: options.keepalive === true,
    });
    if (!res.ok) {
      throw new Error(await errorDetail(res, 'The alert settings could not be saved.'));
    }
    setSyncState({ endpoint, rulesKey: rulesKey(mode, muted), error: null });
  };
  const next = saving.catch(() => {}).then(run);
  saving = next;
  return next;
}

/** Ask the server for one test alert on this device. Throws an Error with plain words. */
export async function sendTestAlert(endpoint: string): Promise<void> {
  const res = await fetch(TEST_ALERT_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ endpoint }),
  });
  if (!res.ok) {
    throw new Error(await errorDetail(res, 'The test alert could not be sent.'));
  }
}

/** The push endpoint of this browser, when it is subscribed. */
export function useDeviceEndpoint(): string | null {
  const push = usePush();
  return useMemo(() => {
    if (!push.isSubscribed || !push.currentSubscriptionId) return null;
    return push.allSubscriptions.find((s) => s.id === push.currentSubscriptionId)?.endpoint ?? null;
  }, [push.isSubscribed, push.currentSubscriptionId, push.allSubscriptions]);
}

function notificationsAllowed(): boolean {
  return typeof Notification !== 'undefined' && Notification.permission === 'granted';
}

export interface PushCover {
  /** True when this device gets a system notification (with sound) for the message. */
  covers: (msg: Message, kind: AlertKind) => boolean;
}

/**
 * Keeps the server's rules for this device current, and tells whether a push
 * alert covers a message on this device (so the page stays quiet).
 */
export function usePushAlertSync(): PushCover {
  const push = usePush();
  const endpoint = useDeviceEndpoint();
  const prefs = useSoundPrefs();
  const key = rulesKey(prefs.mode, prefs.muted);

  const endpointRef = useRef<string | null>(endpoint);
  const pushListRef = useRef<string[]>(push.pushConversations);
  useEffect(() => {
    endpointRef.current = endpoint;
    pushListRef.current = push.pushConversations;
  }, [endpoint, push.pushConversations]);

  useEffect(() => {
    if (!endpoint) {
      if (syncState.endpoint || syncState.error) {
        setSyncState({ endpoint: null, rulesKey: null, error: null });
      }
      return;
    }
    if (syncState.endpoint === endpoint && syncState.rulesKey === key) return;
    let cancelled = false;
    let attempt = 0;
    let timer = 0;
    const run = (keepalive = false) => {
      timer = 0;
      // always the current settings: a later change is never undone by an older save
      const { mode, muted } = getSoundPrefs();
      saveDeviceRules(endpoint, mode, muted, { keepalive }).catch((err: unknown) => {
        if (cancelled) return;
        setSyncState({
          endpoint: syncState.endpoint,
          rulesKey: syncState.rulesKey,
          error: err instanceof Error ? err.message : 'The alert settings could not be saved.',
        });
        if (attempt < RETRY_MS.length) {
          timer = window.setTimeout(run, RETRY_MS[attempt++]);
        }
      });
    };
    // the app is being closed or hidden with a change not sent yet: send it now
    const flush = () => {
      if (timer && document.visibilityState === 'hidden') {
        window.clearTimeout(timer);
        run(true);
      }
    };
    const flushOnExit = () => {
      if (timer) {
        window.clearTimeout(timer);
        run(true);
      }
    };
    document.addEventListener('visibilitychange', flush);
    window.addEventListener('pagehide', flushOnExit);
    timer = window.setTimeout(run, SAVE_DELAY_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', flush);
      window.removeEventListener('pagehide', flushOnExit);
    };
  }, [endpoint, key]);

  return useMemo<PushCover>(
    () => ({
      covers: (msg, kind) => {
        const ep = endpointRef.current;
        if (!ep || !notificationsAllowed()) return false;
        const stateKey = messageStateKey(msg);
        if (!stateKey) return false;
        // the core app's own push list reaches every device
        if (pushListRef.current.includes(stateKey)) return true;
        const current = getSoundPrefs();
        const synced = getRulesSyncState();
        if (synced.endpoint !== ep || synced.rulesKey !== rulesKey(current.mode, current.muted)) {
          return false;
        }
        return wantsAlert(kind, stateKey, current);
      },
    }),
    []
  );
}

/** Tests only. */
export function resetRulesSyncForTests(): void {
  syncState = { endpoint: null, rulesKey: null, error: null };
  saving = Promise.resolve();
}
