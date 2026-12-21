import { useSyncExternalStore } from 'react';

import {
  getChosenRadio,
  getRadiosState,
  subscribeRadios,
  type OthexRadiosState,
} from './radioChoice';

/** Othex: the cached profile radio list; refreshes in the background while in use. */
export function useRadios(): OthexRadiosState | null {
  return useSyncExternalStore(subscribeRadios, getRadiosState, getRadiosState);
}

/** Othex: the radio picked in the send bar (null = best radio, automatic). */
export function useChosenRadio(): number | null {
  return useSyncExternalStore(subscribeRadios, getChosenRadio, getChosenRadio);
}
