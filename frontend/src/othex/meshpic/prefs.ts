// Othex: image preview setting for this device (localStorage).
//
// Previews of meshpic links are loaded by the browser straight from
// meshpic.org, which then sees this device's address. So the default is
// tap-to-load; loading them automatically is a choice.

import { useSyncExternalStore } from 'react';

export interface MeshpicPrefs {
  /** Load previews of meshpic links without a tap. */
  autoLoad: boolean;
}

export const MESHPIC_PREFS_KEY = 'othex_meshpic_prefs_v1';
export const DEFAULT_MESHPIC_PREFS: MeshpicPrefs = Object.freeze({ autoLoad: false });

function sanitize(raw: unknown): MeshpicPrefs {
  const base = { ...DEFAULT_MESHPIC_PREFS };
  if (raw && typeof raw === 'object') {
    const r = raw as Record<string, unknown>;
    if (typeof r.autoLoad === 'boolean') base.autoLoad = r.autoLoad;
  }
  return base;
}

function read(): MeshpicPrefs {
  try {
    const raw = window.localStorage.getItem(MESHPIC_PREFS_KEY);
    return sanitize(raw ? (JSON.parse(raw) as unknown) : null);
  } catch {
    return sanitize(null);
  }
}

let current: MeshpicPrefs | null = null;
const listeners = new Set<() => void>();
let storageListening = false;

function emit() {
  for (const listener of listeners) listener();
}

export function getMeshpicPrefs(): MeshpicPrefs {
  if (current === null) current = read();
  return current;
}

export function setMeshpicPrefs(patch: Partial<MeshpicPrefs>): MeshpicPrefs {
  current = sanitize({ ...getMeshpicPrefs(), ...patch });
  try {
    window.localStorage.setItem(MESHPIC_PREFS_KEY, JSON.stringify(current));
  } catch {
    // private mode or full storage: the setting still holds for this visit
  }
  emit();
  return current;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (!storageListening) {
    storageListening = true;
    window.addEventListener('storage', (event: StorageEvent) => {
      if (event.key === MESHPIC_PREFS_KEY) {
        current = read();
        emit();
      }
    });
  }
  return () => {
    listeners.delete(listener);
  };
}

export function useMeshpicPrefs(): MeshpicPrefs {
  return useSyncExternalStore(subscribe, getMeshpicPrefs, getMeshpicPrefs);
}

/** Tests only. */
export function resetMeshpicPrefsCache(): void {
  current = null;
}
