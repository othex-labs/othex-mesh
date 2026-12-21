// Othex: one shared "small screen" flag (below the md breakpoint), live with resizes.

import { useSyncExternalStore } from 'react';

export const SMALL_SCREEN_QUERY = '(max-width: 767px)';

function query(): MediaQueryList | null {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(SMALL_SCREEN_QUERY)
    : null;
}

function subscribe(onChange: () => void): () => void {
  const mq = query();
  if (!mq) return () => {};
  if (typeof mq.addEventListener === 'function') {
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }
  mq.addListener?.(onChange);
  return () => mq.removeListener?.(onChange);
}

function snapshot(): boolean {
  return query()?.matches ?? false;
}

export function useSmallScreen(): boolean {
  return useSyncExternalStore(subscribe, snapshot, () => false);
}
