// Othex: sound settings for this device (localStorage), shared by the chime,
// the chat-header speaker toggle and Settings > Sounds and alerts.

import { useSyncExternalStore } from 'react';

export type SoundMode = 'all' | 'important';

export interface SoundPrefs {
  /** Master switch for the in-app chime. */
  enabled: boolean;
  /** 'all' = every message; 'important' = DMs and mentions only. */
  mode: SoundMode;
  /** 0..1 */
  volume: number;
  /** Conversation state keys ("channel-<key>", "contact-<key>") with sound off. */
  muted: string[];
  /** Othex 1.2.0: push this device an alert when a favorite goes quiet or comes back. */
  nodeAlerts: boolean;
}

export const SOUND_PREFS_KEY = 'othex_sound_prefs_v1';
export const DEFAULT_SOUND_PREFS: SoundPrefs = Object.freeze({
  enabled: true,
  mode: 'all',
  volume: 0.6,
  muted: [] as string[],
  nodeAlerts: false,
}) as SoundPrefs;
export const MAX_MUTED = 500;

function sanitize(raw: unknown): SoundPrefs {
  const base = { ...DEFAULT_SOUND_PREFS, muted: [] as string[] };
  if (!raw || typeof raw !== 'object') return base;
  const r = raw as Record<string, unknown>;
  if (typeof r.enabled === 'boolean') base.enabled = r.enabled;
  if (r.mode === 'all' || r.mode === 'important') base.mode = r.mode;
  if (typeof r.volume === 'number' && Number.isFinite(r.volume)) {
    base.volume = Math.min(1, Math.max(0, r.volume));
  }
  if (typeof r.nodeAlerts === 'boolean') base.nodeAlerts = r.nodeAlerts;
  if (Array.isArray(r.muted)) {
    base.muted = Array.from(
      new Set(r.muted.filter((k): k is string => typeof k === 'string' && k.length <= 80))
    ).slice(0, MAX_MUTED);
  }
  return base;
}

function read(): SoundPrefs {
  try {
    const raw = window.localStorage.getItem(SOUND_PREFS_KEY);
    return sanitize(raw ? (JSON.parse(raw) as unknown) : null);
  } catch {
    return sanitize(null);
  }
}

let current: SoundPrefs | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) listener();
}

export function getSoundPrefs(): SoundPrefs {
  if (current === null) current = read();
  return current;
}

export function setSoundPrefs(patch: Partial<SoundPrefs>): SoundPrefs {
  current = sanitize({ ...getSoundPrefs(), ...patch });
  try {
    window.localStorage.setItem(SOUND_PREFS_KEY, JSON.stringify(current));
  } catch {
    // private mode or full storage: the setting still holds for this visit
  }
  emit();
  return current;
}

export function isSoundMuted(stateKey: string): boolean {
  return getSoundPrefs().muted.includes(stateKey);
}

export function setSoundMuted(stateKey: string, muted: boolean): void {
  const list = getSoundPrefs().muted.filter((k) => k !== stateKey);
  setSoundPrefs({ muted: muted ? [...list, stateKey] : list });
}

/** Keep a conversation quiet when its key changes (a contact's full key becomes known). */
export function renameSoundMuted(oldKey: string, newKey: string): void {
  const muted = getSoundPrefs().muted;
  if (oldKey === newKey || !muted.includes(oldKey)) return;
  setSoundPrefs({ muted: Array.from(new Set(muted.map((k) => (k === oldKey ? newKey : k)))) });
}

let storageListening = false;

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (!storageListening) {
    storageListening = true;
    // another tab of the app changed the settings
    window.addEventListener('storage', (event: StorageEvent) => {
      if (event.key === SOUND_PREFS_KEY) {
        current = read();
        emit();
      }
    });
  }
  return () => {
    listeners.delete(listener);
  };
}

export function useSoundPrefs(): SoundPrefs {
  return useSyncExternalStore(subscribe, getSoundPrefs, getSoundPrefs);
}

/** Tests only: forget the cached copy so the next read comes from localStorage. */
export function resetSoundPrefsCache(): void {
  current = null;
}
