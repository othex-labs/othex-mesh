// Othex: a conversation counts as read only while someone is really looking:
// the tab is visible and focused, and the message list is at the newest
// messages (scrolled up reading history, new ones stay unread). Until the list
// has loaded and says so, the gate is closed: opening a conversation at an old
// search result, or while it is still loading, never marks anything read.

import { useSyncExternalStore } from 'react';

type Listener = () => void;
const listeners = new Set<Listener>();
/** Conversation state key -> the list is at the newest messages. Unknown = no. */
const atLatest = new Map<string, boolean>();
let version = 0;

function emit(): void {
  version++;
  listeners.forEach((l) => l());
}

function subscribe(l: Listener): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

/** MessageList reports whether the newest messages are in view. */
export function setAtLatest(stateKey: string, value: boolean): void {
  if ((atLatest.get(stateKey) ?? false) === value) return;
  atLatest.set(stateKey, value);
  emit();
}

/** The list for this conversation went away: closed until it reports again. */
export function forgetAtLatest(stateKey: string): void {
  if (!atLatest.delete(stateKey)) return;
  emit();
}

export function isAtLatest(stateKey: string | null): boolean {
  return stateKey === null ? true : (atLatest.get(stateKey) ?? false);
}

export function pageHasAttention(): boolean {
  if (typeof document === 'undefined') return true;
  if (document.visibilityState === 'hidden') return false;
  return typeof document.hasFocus === 'function' ? document.hasFocus() : true;
}

let attention = pageHasAttention();
let attached = false;
function attach(): void {
  if (attached || typeof window === 'undefined') return;
  attached = true;
  const update = () => {
    const next = pageHasAttention();
    if (next !== attention) {
      attention = next;
      emit();
    }
  };
  document.addEventListener('visibilitychange', update);
  window.addEventListener('focus', update);
  window.addEventListener('blur', update);
}

function getVersion(): number {
  return version;
}

/** True while the conversation is really being looked at. */
export function useReadGate(stateKey: string | null): boolean {
  attach();
  useSyncExternalStore(subscribe, getVersion, getVersion);
  return attention && isAtLatest(stateKey);
}

/** Same answer outside React (for message events). */
export function readGateOpen(stateKey: string | null): boolean {
  attach();
  return attention && isAtLatest(stateKey);
}

/** Test helper. */
export function resetReadGateForTest(): void {
  attach();
  atLatest.clear();
  attention = pageHasAttention();
  emit();
}
