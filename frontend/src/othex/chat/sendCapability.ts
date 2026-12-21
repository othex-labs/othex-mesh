// Othex: can this conversation send right now, and if not, why. One answer for
// the composer (Send button, reason line, radio line). The text always stays
// editable; only Send waits.

import { useEffect, useState } from 'react';

import { useCapabilities, useServerReachable } from '../capabilities';
import { useChannelSlotEvents, useChannelSlots, type RadioSlotMap } from '../channelRadio';
import { hasManyRadios, type OthexRadio, type OthexRadiosState } from '../radioChoice';
import { useChosenRadio, useRadios } from '../useRadios';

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
  if (picked && !picked.online) {
    return {
      kind: 'chosen-offline',
      reason: picked.connecting
        ? `${picked.label} is connecting. Send waits for it.`
        : `${picked.label} is offline.`,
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
    const status = picked.online ? 'ready' : picked.connecting ? 'connecting' : 'offline';
    return { label: `${picked.label} · ${status}`, status, ready: picked.online };
  }
  const online = radios.radios.filter((r) => r.online).length;
  const count = online > 0 ? `${online} of ${radios.radios.length} ready` : 'none ready';
  const next =
    online > 0 && pick?.radio_id != null
      ? (pick.label ?? radios.radios.find((r) => r.id === pick.radio_id)?.label ?? null)
      : null;
  const status = next ? `${next} sends · ${count}` : count;
  return { label: `Best radio (auto) · ${status}`, status, ready: online > 0 };
}

/**
 * Which radio auto would use for this conversation, asked of the server while
 * several radios are set up and none is picked. Asks again when the conversation,
 * the online radios or the slots change, on any radio (not only the one whose map
 * is shown); a failed ask just leaves it unknown.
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
  const onlineKey = radios
    ? radios.radios
        .filter((r) => r.online)
        .map((r) => r.id)
        .join(',')
    : '';
  const slotsKey = slotMap ? Object.keys(slotMap.slots).sort().join(',') : '';
  const slotEvents = useChannelSlotEvents();
  const [answer, setAnswer] = useState<{ url: string; pick: RadioPick } | null>(null);
  useEffect(() => {
    if (!url) return;
    let live = true;
    fetch(url, { headers: { Accept: 'application/json' } })
      .then((res) => (res.ok ? (res.json() as Promise<RadioPick>) : null))
      .then((pick) => {
        if (live && pick) setAnswer({ url, pick });
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [url, onlineKey, slotsKey, slotEvents]);
  return url && answer?.url === url ? answer.pick : null;
}

/** Send block for the open conversation, from the shared radio, slot and link state. */
export function useSendBlock(
  conversation: { type: string; id: string } | null,
  radioConnected: boolean,
  pick: RadioPick | null = null
): SendBlock | null {
  const radios = useRadios();
  const chosen = useChosenRadio();
  const slotMap = useChannelSlots();
  const serverReachable = useServerReachable();
  const { readOnly } = useCapabilities();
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
