// Othex 1.2.0: when the app uses the phone navigation (menu drawer + bottom tabs).
//
// Below 768px it always does. A short landscape screen up to 1023px wide does
// too ("compact landscape", e.g. a phone on its side): the 256px sidebar would
// leave room for one conversation, so it moves into the drawer and the tab bar
// comes back. The matching Tailwind variant is
// `[@media(max-width:1023px)_and_(max-height:499px)]:` (written out in each
// component so Tailwind can see it).

import { useSyncExternalStore } from 'react';

export const COMPACT_LANDSCAPE_QUERY = '(max-width: 1023px) and (max-height: 499px)';
export const PHONE_NAV_QUERY = `(max-width: 767px), ${COMPACT_LANDSCAPE_QUERY}`;

function query(): MediaQueryList | null {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(PHONE_NAV_QUERY)
    : null;
}

/** True while the drawer and bottom tabs stand in for the sidebar. */
export function isPhoneNav(): boolean {
  return query()?.matches ?? false;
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

/** Live version of isPhoneNav(), following resizes and rotation. */
export function usePhoneNav(): boolean {
  return useSyncExternalStore(subscribe, isPhoneNav, () => false);
}
