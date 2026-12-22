import { useEffect, useSyncExternalStore } from 'react';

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

const mainRadio = () => getRadiosState()?.radios.find((r) => r.is_primary);
const mainRadioName = () => mainRadio()?.name ?? null;
const mainRadioKey = () => mainRadio()?.pubkey?.toLowerCase() ?? null;

/** The list and the settings may differ for a moment. After that the settings are read again,
 * a few times when a read fails or was answered before the change. */
const READ_AGAIN_AFTER_MS = [500, 4_000, 15_000];
/** And after that with every new list, while the two still differ. */
const THEN_WITH_THE_LIST_MS = 20_000;

/** Othex: reads the main radio's settings again while the list has another name or public key for
 * it (changed on another device or by another app), whichever of the two came in last. */
export function useRadioChangedElsewhere(
  config: { name: string; public_key: string } | null,
  readAgain: () => unknown
): void {
  const listedName = useSyncExternalStore(subscribeRadios, mainRadioName, mainRadioName);
  const listedKey = useSyncExternalStore(subscribeRadios, mainRadioKey, mainRadioKey);
  const name = config?.name;
  const key = config?.public_key?.toLowerCase();
  useEffect(() => {
    const differs = (listed: string | null, read: string | undefined) =>
      listed !== null && read !== undefined && listed !== read;
    if (!differs(listedName, name) && !differs(listedKey, key)) return;
    const timers = READ_AGAIN_AFTER_MS.map((ms) => setTimeout(() => void readAgain(), ms));
    const since = Date.now();
    const stop = subscribeRadios(() => {
      if (Date.now() - since >= THEN_WITH_THE_LIST_MS) void readAgain();
    });
    return () => {
      timers.forEach(clearTimeout);
      stop();
    };
  }, [listedName, listedKey, name, key, readAgain]);
}

/** Othex: the radio that sends: this device's pick, else the default (null = best radio, automatic). */
export function useChosenRadio(): number | null {
  return useSyncExternalStore(subscribeRadios, getChosenRadio, getChosenRadio);
}
