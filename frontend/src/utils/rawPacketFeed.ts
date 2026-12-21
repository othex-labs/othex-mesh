import { MeshCoreDecoder, PayloadType, Utils } from '@michaelhart/meshcore-decoder';

import type { RawPacket } from '../types';
import { createDecoderOptions, decodePacketSummary } from './rawPacketInspector';
import { KNOWN_PAYLOAD_TYPES } from './rawPacketStats';

/** Decoder options as built by createDecoderOptions (undefined when no channel keys). */
export type RawPacketDecoderOptions = ReturnType<typeof createDecoderOptions>;

/** Everything a Packets row (and the type filter) needs from one packet. */
export interface RawPacketRowInfo {
  /** One-line summary, e.g. "GT from Ridge Relay in #harbor via 1A, 2B". */
  summary: string;
  /** Flood | Direct | TransportFlood | TransportDirect | Unknown. */
  routeType: string;
  /** One of KNOWN_PAYLOAD_TYPES ('Unknown' when invalid or unrecognized). */
  payloadType: string;
  /** Best sender label we can show without contacts, or null. */
  sender: string | null;
}

const KNOWN_PAYLOAD_TYPE_SET = new Set<string>(KNOWN_PAYLOAD_TYPES);

function senderFromDecoded(
  packet: RawPacket,
  decoded: ReturnType<typeof MeshCoreDecoder.decode>
): string | null {
  if (packet.decrypted_info?.sender) return packet.decrypted_info.sender;
  if (!decoded.isValid || !decoded.payload.decoded) return null;
  const payload = decoded.payload.decoded as {
    publicKey?: string;
    appData?: { name?: string };
    decrypted?: { sender?: string };
    sourceHash?: string;
    senderPublicKey?: string;
  };
  switch (decoded.payloadType) {
    case PayloadType.Advert:
      return payload.appData?.name || payload.publicKey?.slice(0, 8).toUpperCase() || null;
    case PayloadType.GroupText:
      return payload.decrypted?.sender || null;
    case PayloadType.TextMessage:
    case PayloadType.Request:
    case PayloadType.Response:
      return payload.sourceHash?.toUpperCase() || null;
    case PayloadType.AnonRequest:
      return payload.senderPublicKey?.slice(0, 8).toUpperCase() || null;
    default:
      return null;
  }
}

/** Decode one packet for the feed. Prefer the cache below; this does the real work. */
export function decodeRawPacketRow(
  packet: RawPacket,
  decoderOptions?: RawPacketDecoderOptions
): RawPacketRowInfo {
  const { summary, routeType } = decodePacketSummary(packet, decoderOptions);
  let payloadType = 'Unknown';
  let sender: string | null = packet.decrypted_info?.sender || null;
  try {
    const decoded = MeshCoreDecoder.decode(packet.data, decoderOptions);
    if (decoded.isValid) {
      const name = Utils.getPayloadTypeName(decoded.payloadType);
      payloadType = KNOWN_PAYLOAD_TYPE_SET.has(name) ? name : 'Unknown';
    }
    sender = senderFromDecoded(packet, decoded);
  } catch {
    // Keep the defaults: an undecodable packet is 'Unknown' with no sender.
  }
  return { summary, routeType, payloadType, sender };
}

export interface RawPacketDecodeCache {
  /** Decoded row info, decoding the packet only the first time it is seen. */
  get(packet: RawPacket): RawPacketRowInfo;
}

/**
 * Decode each packet once. Keyed by packet identity in a WeakMap: packets are immutable
 * once recorded, and an entry is released as soon as its packet leaves the store's
 * bounded buffer, so the cache never outgrows the feed. Build a new cache whenever the
 * decoder options (channel keys) change, since they change the decrypted summaries.
 */
export function createRawPacketDecodeCache(
  decoderOptions?: RawPacketDecoderOptions,
  decode: typeof decodeRawPacketRow = decodeRawPacketRow
): RawPacketDecodeCache {
  const entries = new WeakMap<RawPacket, RawPacketRowInfo>();
  return {
    get(packet) {
      let info = entries.get(packet);
      if (!info) {
        info = decode(packet, decoderOptions);
        entries.set(packet, info);
      }
      return info;
    },
  };
}

export type PacketEmptyState = 'waiting' | 'all-hidden' | 'no-match';

/**
 * Which empty state the Packets list shows, or null when there are rows.
 * - 'all-hidden': every type filter is off (wins even with an empty buffer, because
 *   new traffic would stay hidden too).
 * - 'waiting': nothing buffered yet.
 * - 'no-match': packets are buffered but the filters/search leave none.
 */
export function packetEmptyState(
  total: number,
  matching: number,
  allTypesHidden: boolean
): PacketEmptyState | null {
  if (matching > 0) return null;
  if (allTypesHidden) return 'all-hidden';
  if (total === 0) return 'waiting';
  return 'no-match';
}
