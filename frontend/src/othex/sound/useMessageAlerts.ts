// Othex: chime for new messages that arrive live over the websocket.
//
// Wraps the core app's websocket handlers (App.tsx). One decision per message,
// made before the core app's handler runs: which of the page chime, the core app's
// legacy desktop notification and the Web Push alert speaks for it. History
// never reaches this path as a live message (it loads over REST; the server
// marks recovered history and the radio's queued backlog with othex_backfill),
// our own sends are skipped, and duplicate radio paths of one message chime once.
//
// No double sound:
// - a push alert shows while the app is in the background: the core app's legacy
//   desktop notification is skipped (guardDesktopNotify), and the page stays
//   quiet when the push alert sounds (no window of the app on screen);
// - otherwise, when the legacy notification shows, it makes the sound;
// - otherwise the page chimes.

import { useEffect, useMemo, useRef, type MutableRefObject } from 'react';

import type { Channel, Contact, Message } from '../../types';
import { CONTACT_TYPE_ROOM } from '../../types';
import { installAudioUnlock, playChime, soundAvailable, type ChimeKind } from './chime';
import {
  ChimeGate,
  chimeFor,
  classifyMessage,
  DING_GAP_MS,
  messageStateKey,
  type LiveMessage,
} from './policy';
import { isHidden } from '../deletedMessages';
import { getSoundPrefs, renameSoundMuted } from './prefs';
import { usePushAlertSync } from './pushSync';

/** Shared by every tab of the app, so two open tabs chime once. */
export const CROSS_TAB_KEY = 'othex_chime_last';
/** A tab in the background waits this long, so a tab on screen can chime first. */
export const BACKGROUND_TAB_DELAY_MS = 300;
/** A delayed chime later than this (a suspended tab waking up) is dropped. */
const LATE_CHIME_MS = 1500;

// Messages whose legacy desktop notification is skipped (see guardDesktopNotify).
const quietDesktop = new WeakSet<object>();
const guarded = new WeakMap<(msg: Message) => void, (msg: Message) => void>();

/**
 * The core app's legacy desktop notification, skipped for messages that a push
 * alert covers, history, our own echoes and quiet conversations. App.tsx
 * passes this in place of notifyIncomingMessage.
 */
export function guardDesktopNotify<F extends ((msg: Message) => void) | undefined>(fn: F): F {
  if (!fn) return fn;
  let wrapped = guarded.get(fn);
  if (!wrapped) {
    wrapped = (msg: Message) => {
      if (!quietDesktop.has(msg)) fn(msg);
    };
    guarded.set(fn, wrapped);
  }
  return wrapped as F;
}

export interface MessageAlertContext {
  myNameRef: MutableRefObject<string | null>;
  blockedKeysRef: MutableRefObject<string[]>;
  blockedNamesRef: MutableRefObject<string[]>;
  channelsRef: MutableRefObject<Channel[]>;
  contacts: Contact[];
  /** The core app's per-conversation desktop notification switch (the bell). */
  isConversationNotificationsEnabled: (type: 'channel' | 'contact', id: string) => boolean;
}

/** Same rule as the core app's websocket handler (hooks/useRealtimeAppState.ts). */
export function isBlockedMessage(msg: Message, keys: string[], names: string[]): boolean {
  if (msg.outgoing) return false;
  if (keys.length > 0) {
    if (msg.type === 'PRIV' && keys.includes(msg.conversation_key.toLowerCase())) return true;
    if (msg.type === 'CHAN' && msg.sender_key && keys.includes(msg.sender_key.toLowerCase())) {
      return true;
    }
  }
  return names.length > 0 && !!msg.sender_name && names.includes(msg.sender_name);
}

function pageHidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden';
}

function pageInBackground(): boolean {
  if (typeof document === 'undefined') return false;
  return document.visibilityState !== 'visible' || !document.hasFocus();
}

/** Browsers that can show the core app's page notifications (phones need the service worker). */
function pageNotificationsWork(): boolean {
  if (typeof navigator === 'undefined') return false;
  const mobile = (navigator as Navigator & { userAgentData?: { mobile?: boolean } }).userAgentData
    ?.mobile;
  return mobile !== true && !/Android|iPhone|iPad/i.test(navigator.userAgent);
}

/** One chime across tabs: false when another tab chimed moments ago. */
export function claimCrossTab(nowMs: number): boolean {
  // a tab that cannot play (no tap yet) must not take the turn from one that can
  if (!soundAvailable()) return false;
  try {
    const last = Number(window.localStorage.getItem(CROSS_TAB_KEY) || 0);
    if (Number.isFinite(last) && nowMs - last >= 0 && nowMs - last < DING_GAP_MS) return false;
    window.localStorage.setItem(CROSS_TAB_KEY, String(nowMs));
  } catch {
    // no storage: this tab decides alone
  }
  return true;
}

type Handlers = {
  onMessage?: (msg: Message) => void;
  onContactResolved?: (previousPublicKey: string, contact: Contact) => void;
};

export function useMessageAlerts<H extends Handlers>(handlers: H, context: MessageAlertContext): H {
  const pushCover = usePushAlertSync();
  const gateRef = useRef<ChimeGate | null>(null);
  if (gateRef.current === null) gateRef.current = new ChimeGate();

  const contextRef = useRef(context);
  const roomKeysRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    contextRef.current = context;
  });
  useEffect(() => {
    roomKeysRef.current = new Set(
      context.contacts.filter((c) => c.type === CONTACT_TYPE_ROOM).map((c) => c.public_key)
    );
  }, [context.contacts]);

  const timersRef = useRef<Set<number>>(new Set());
  useEffect(() => {
    installAudioUnlock();
    const timers = timersRef.current;
    return () => {
      for (const t of timers) window.clearTimeout(t);
      timers.clear();
    };
  }, []);

  /** Decide, before the core app runs, who speaks for this message; returns the chime to play. */
  const decide = useMemo(
    () =>
      (msg: LiveMessage): ChimeKind | null => {
        const ctx = contextRef.current;
        const isRoom = (key: string) => roomKeysRef.current.has(key);
        const kind = classifyMessage(msg, ctx.myNameRef.current, isRoom);
        const stateKey = messageStateKey(msg);
        const prefs = getSoundPrefs();
        // the push alert shows something while the app is in the background,
        // and sounds when no window of the app is on screen (frontend/public/sw.js)
        const pushShows = !!kind && pageInBackground() && pushCover.covers(msg, kind);
        const pushSounds = pushShows && pageHidden();
        if (
          msg.othex_backfill ||
          !kind ||
          pushShows ||
          (stateKey !== null && prefs.muted.includes(stateKey))
        ) {
          quietDesktop.add(msg);
        }

        const gate = gateRef.current!;
        if (!gate.firstSighting(msg)) return null;
        const now = Date.now();
        const chime = chimeFor(msg, {
          prefs,
          myName: ctx.myNameRef.current,
          isRoom,
          isChannelMuted: (key) => ctx.channelsRef.current.some((c) => c.key === key && c.muted),
          isBlocked: (m) =>
            isBlockedMessage(m, ctx.blockedKeysRef.current, ctx.blockedNamesRef.current),
          systemAlertCovers: (m: Message) => {
            if (pushSounds) return true;
            if (pushShows) return false; // the legacy notification is skipped then
            const type = m.type === 'PRIV' ? 'contact' : 'channel';
            return (
              pageNotificationsWork() &&
              pageInBackground() &&
              ctx.isConversationNotificationsEnabled(type, m.conversation_key)
            );
          },
          nowMs: now,
        });
        if (!chime || !gate.take(now)) return null;
        return chime;
      },
    [pushCover]
  );

  const play = useMemo(
    () => (chime: ChimeKind, msg: Message) => {
      const stillWanted = () => {
        const prefs = getSoundPrefs();
        const stateKey = messageStateKey(msg);
        // deleted from the archive while a background tab waited: stay quiet
        if (isHidden(msg.id)) return false;
        return prefs.enabled && !(stateKey !== null && prefs.muted.includes(stateKey));
      };
      const run = () => {
        if (stillWanted() && claimCrossTab(Date.now())) playChime(chime, getSoundPrefs().volume);
      };
      if (!pageHidden()) {
        run();
        return;
      }
      const due = Date.now() + BACKGROUND_TAB_DELAY_MS;
      const timer = window.setTimeout(() => {
        timersRef.current.delete(timer);
        if (Date.now() - due <= LATE_CHIME_MS) run();
      }, BACKGROUND_TAB_DELAY_MS);
      timersRef.current.add(timer);
    },
    []
  );

  return useMemo(() => {
    const base = handlers.onMessage;
    const baseResolved = handlers.onContactResolved;
    return {
      ...handlers,
      onMessage: (msg: Message) => {
        let chime: ChimeKind | null = null;
        try {
          chime = decide(msg);
        } catch {
          // a chime must never break message handling
        }
        try {
          base?.(msg);
        } finally {
          try {
            if (chime) play(chime, msg);
          } catch {
            // as above
          }
        }
      },
      ...(baseResolved
        ? {
            onContactResolved: (previousPublicKey: string, contact: Contact) => {
              try {
                // a quiet conversation stays quiet when the sender's full key is learned
                renameSoundMuted(`contact-${previousPublicKey}`, `contact-${contact.public_key}`);
              } catch {
                // never break the core app's handler
              }
              baseResolved(previousPublicKey, contact);
            },
          }
        : {}),
    };
  }, [handlers, decide, play]);
}
