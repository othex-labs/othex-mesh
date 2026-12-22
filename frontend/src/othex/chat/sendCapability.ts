// Othex: can this conversation send right now, and if not, why. One answer for
// the composer (Send button, reason line, radio line). The text always stays
// editable; only Send waits.

import { useEffect, useRef, useState } from 'react';

import { useCapabilities, useServerReachable } from '../capabilities';
import { useChannelSlotEvents, useChannelSlots, type RadioSlotMap } from '../channelRadio';
import {
  hasManyRadios,
  isStarting,
  refreshRadiosAfterChange,
  type OthexRadio,
  type OthexRadiosState,
} from '../radioChoice';
import { useChosenRadio, useRadios } from '../useRadios';
import { onOthexChatEvent, ROUTES_EVENT } from './chatEvents';

export type SendBlockKind =
  | 'server'
  | 'listen-only'
  | 'chosen-offline'
  | 'radio-offline'
  | 'channel-off-radio';

export interface SendBlock {
  kind: SendBlockKind;
  /** One calm line under the composer. */
  reason: string;
}

export interface SendCapabilityInput {
  serverReachable: boolean;
  /** Server-wide listen-only mode. */
  readOnly: boolean;
  /** Main radio link from the health event. */
  radioConnected: boolean;
  radios: OthexRadiosState | null;
  /** Radio picked in the send bar; null = auto. */
  chosen: number | null;
  conversationType: 'channel' | 'contact' | 'raw' | string;
  channelKey?: string | null;
  /** Slot map of the chosen (or main) radio. */
  slotMap?: RadioSlotMap | null;
  /** The server's answer for which radio auto would use (several radios only). */
  pick?: RadioPick | null;
}

/** GET /api/othex/radios/pick: the radio "Best radio (auto)" would send on. */
export interface RadioPick {
  radio_id: number | null;
  label?: string | null;
  /** Channels only: whether that radio holds the channel in a slot. */
  in_slot?: boolean;
  slot?: number | null;
  /** Channels only: every online radio holding the channel, best first. */
  holders?: { radio_id: number; label: string | null; slot: number }[];
  detail?: string;
}

export const PICK_URL = './api/othex/radios/pick';

/** The pick question for a conversation, or null when there is nothing to ask. */
export function pickUrl(type: string, id: string): string | null {
  if (!id) return null;
  if (type === 'channel') return `${PICK_URL}?channel=${encodeURIComponent(id)}`;
  if (type === 'contact') return `${PICK_URL}?contact=${encodeURIComponent(id)}`;
  return null;
}

export function chosenRadio(
  radios: OthexRadiosState | null,
  chosen: number | null
): OthexRadio | null {
  if (chosen === null || !radios) return null;
  return radios.radios.find((r) => r.id === chosen) ?? null;
}

export function sendBlock(input: SendCapabilityInput): SendBlock | null {
  if (!input.serverReachable) {
    return { kind: 'server', reason: 'The server cannot be reached. Your text is kept.' };
  }
  if (input.readOnly || input.radios?.read_only) {
    return { kind: 'listen-only', reason: 'Listen only: sending is off on the server.' };
  }
  const picked = chosenRadio(input.radios, input.chosen);
  if (picked && isStarting(picked)) {
    return {
      kind: 'chosen-offline',
      reason: `${picked.label} is still starting. Send waits for it.`,
    };
  }
  if (picked && !picked.online) {
    return {
      kind: 'chosen-offline',
      reason: picked.connecting
        ? `${picked.label} is connecting. Send waits for it.`
        : `${picked.label} is offline.`,
    };
  }
  // A single radio is never picked, so it is looked at here too
  const all = input.radios?.radios ?? [];
  const starting = all.filter(isStarting);
  if (!picked && starting.length > 0 && all.every((r) => !r.online || isStarting(r))) {
    return {
      kind: 'radio-offline',
      reason:
        starting.length === 1
          ? `${starting[0].label} is still starting. Send waits for it.`
          : 'The radios are still starting. Send waits for them.',
    };
  }
  const anyOnline = input.radioConnected || !!input.radios?.radios.some((r) => r.online);
  if (!anyOnline) {
    return { kind: 'radio-offline', reason: 'No radio is connected right now.' };
  }
  // A protected radio only sends on channels it already holds. With several radios
  // on auto the server may pick another one, so only a single or picked radio counts.
  const map = input.slotMap;
  const singleOrPicked = !!picked || !input.radios || !hasManyRadios(input.radios);
  if (
    input.conversationType === 'channel' &&
    input.channelKey &&
    singleOrPicked &&
    map &&
    map.known &&
    map.protect_radio &&
    map.slots[input.channelKey.toUpperCase()] === undefined
  ) {
    return {
      kind: 'channel-off-radio',
      reason: `This channel is not on ${map.radio_label}. Use Put on radio in the channel info.`,
    };
  }
  // Several radios on auto: the server says whether any online radio holds it.
  const pick = input.pick;
  if (
    input.conversationType === 'channel' &&
    input.channelKey &&
    !singleOrPicked &&
    map?.protect_radio &&
    pick &&
    pick.in_slot === false &&
    (pick.holders?.length ?? 0) === 0 &&
    !(map.known && map.slots[input.channelKey.toUpperCase()] !== undefined)
  ) {
    return {
      kind: 'channel-off-radio',
      reason: 'This channel is not on any radio. Use Put on radio in the channel info.',
    };
  }
  return null;
}

/** Readiness line for the radio that will send ("Main radio · ready"). */
export function sendingRadioLine(
  radios: OthexRadiosState | null,
  chosen: number | null,
  pick: RadioPick | null = null
): { label: string; status: string; ready: boolean } | null {
  if (!radios || !hasManyRadios(radios)) return null;
  const picked = chosenRadio(radios, chosen);
  if (picked) {
    const status = isStarting(picked)
      ? 'starting'
      : picked.online
        ? 'ready'
        : picked.connecting
          ? 'connecting'
          : 'offline';
    return { label: `${picked.label} · ${status}`, status, ready: status === 'ready' };
  }
  const online = radios.radios.filter((r) => r.online && !isStarting(r)).length;
  const count = online > 0 ? `${online} of ${radios.radios.length} ready` : 'none ready';
  const next =
    online > 0 && pick?.radio_id != null
      ? (radios.radios.find((r) => r.id === pick.radio_id)?.label ?? pick.label ?? null)
      : null;
  const status = next ? `${next} sends · ${count}` : count;
  return { label: `Best radio (auto) · ${status}`, status, ready: online > 0 };
}

/** One message can bring several route changes: ask once for them. */
const ROUTES_SETTLE_MS = 300;

/** Counts changes of the ways to this contact (null: none is watched). */
function useRouteEvents(contact: string | null): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (contact === null) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const stop = onOthexChatEvent(ROUTES_EVENT, (data) => {
      const key = (data as { public_key?: unknown } | null)?.public_key;
      if (typeof key === 'string' && key.toLowerCase() !== contact.toLowerCase()) return;
      timer ??= setTimeout(() => {
        timer = undefined;
        setCount((n) => n + 1);
      }, ROUTES_SETTLE_MS);
    });
    return () => {
      stop();
      clearTimeout(timer);
    };
  }, [contact]);
  return count;
}

/**
 * Which radio auto would use for this conversation, asked of the server while
 * several radios are set up and none is picked. Asks again when the conversation,
 * the radios that can send, the slots or the ways to the contact change, on any radio (not
 * only the one whose map is shown), and with each new list of the radios (every half minute);
 * a failed ask just leaves it unknown.
 */
export function usePickedRadio(
  conversation: { type: string; id: string } | null,
  radios: OthexRadiosState | null,
  chosen: number | null,
  slotMap: RadioSlotMap | null = null
): RadioPick | null {
  const url =
    conversation && chosen === null && radios && hasManyRadios(radios)
      ? pickUrl(conversation.type, conversation.id)
      : null;
  const readyKey = radios
    ? radios.radios
        .filter((r) => r.online && !isStarting(r))
        .map((r) => r.id)
        .join(',')
    : '';
  const slotsKey = slotMap ? Object.keys(slotMap.slots).sort().join(',') : '';
  const slotEvents = useChannelSlotEvents();
  const routeEvents = useRouteEvents(
    url && conversation?.type === 'contact' ? conversation.id : null
  );
  const [answer, setAnswer] = useState<{
    url: string;
    readyKey: string;
    pick: RadioPick;
  } | null>(null);
  useEffect(() => {
    if (!url) return;
    let live = true;
    fetch(url, { headers: { Accept: 'application/json' } })
      .then((res) => (res.ok ? (res.json() as Promise<RadioPick>) : null))
      .then((pick) => {
        if (live) setAnswer(pick && { url, readyKey, pick });
      })
      .catch(() => {
        if (live) setAnswer(null); // an older answer may be wrong by now
      });
    return () => {
      live = false;
    };
    // the radios themselves: what each one hears best changes without an event
  }, [url, radios, readyKey, slotsKey, slotEvents, routeEvents]);
  // An answer from before a radio came or went says nothing about the ones there now.
  return url && answer?.url === url && answer.readyKey === readyKey ? answer.pick : null;
}

/** Send block for the open conversation, from the shared radio, slot and link state. */
export function useSendBlock(
  conversation: { type: string; id: string } | null,
  radioConnected: boolean,
  pick: RadioPick | null = null,
  radioInitializing = false
): SendBlock | null {
  const radios = useRadios();
  const chosen = useChosenRadio();
  const slotMap = useChannelSlots();
  const serverReachable = useServerReachable();
  const { readOnly } = useCapabilities();
  // The main radio's link is told by the health event, its start-up by the list
  const link = `${radioConnected} ${radioInitializing}`;
  const linkSeen = useRef(link);
  useEffect(() => {
    if (linkSeen.current === link) return;
    linkSeen.current = link;
    void refreshRadiosAfterChange();
  }, [link]);
  if (!conversation) return null;
  return sendBlock({
    serverReachable,
    readOnly,
    radioConnected,
    radios,
    chosen,
    conversationType: conversation.type,
    channelKey: conversation.type === 'channel' ? conversation.id : null,
    slotMap,
    pick,
  });
}
