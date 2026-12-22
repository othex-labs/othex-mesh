// Othex 1.2.0: the packet hash the mesh analyzer uses, worked out in the browser.
// A port of app/path_utils.calculate_packet_hash (MeshCore Packet::calculatePacketHash):
// SHA-256 over the payload type byte [+ the raw path byte as 2 bytes LE for TRACE]
// + the payload, first 16 hex characters, upper case. "0" x 16 when the framing
// is not valid, the same as the server.

import { sha256Hex } from '../othex/bot/state';

export const EMPTY_PACKET_HASH = '0'.repeat(16);

const MAX_PATH_SIZE = 64;
const PAYLOAD_TYPE_TRACE = 9;

/** The payload type, raw path byte and payload, or null when the framing is invalid. */
function parseEnvelope(
  raw: Uint8Array
): { payloadType: number; pathByte: number; payload: Uint8Array } | null {
  if (raw.length < 2) return null;
  const header = raw[0];
  const routeType = header & 0x03;
  const payloadType = (header >> 2) & 0x0f;
  let offset = 1;
  // Transport flood (0) and transport direct (3) carry two 16-bit transport codes.
  if (routeType === 0x00 || routeType === 0x03) {
    if (raw.length < offset + 4) return null;
    offset += 4;
  }
  if (raw.length < offset + 1) return null;
  const pathByte = raw[offset];
  offset += 1;
  const hashMode = (pathByte >> 6) & 0x03;
  if (hashMode === 3) return null; // reserved
  const pathLen = (pathByte & 0x3f) * (hashMode + 1);
  if (pathLen > MAX_PATH_SIZE) return null;
  if (raw.length < offset + pathLen) return null;
  offset += pathLen;
  if (offset >= raw.length) return null; // at least one payload byte
  return { payloadType, pathByte, payload: raw.subarray(offset) };
}

export function calculatePacketHash(raw: Uint8Array): string {
  const envelope = parseEnvelope(raw);
  if (!envelope) return EMPTY_PACKET_HASH;
  const extra = envelope.payloadType === PAYLOAD_TYPE_TRACE ? 2 : 0;
  const data = new Uint8Array(1 + extra + envelope.payload.length);
  data[0] = envelope.payloadType;
  if (extra) {
    data[1] = envelope.pathByte & 0xff;
    data[2] = 0;
  }
  data.set(envelope.payload, 1 + extra);
  return sha256Hex(data).slice(0, 16).toUpperCase();
}

/** The hash of a packet given as hex; "0" x 16 for hex that does not parse. */
export function packetHashFromHex(hex: string): string {
  const clean = hex.replace(/\s+/g, '');
  if (clean.length % 2 !== 0 || !/^[0-9a-f]*$/i.test(clean)) return EMPTY_PACKET_HASH;
  const bytes = new Uint8Array(clean.length / 2);
  for (let i = 0; i < bytes.length; i += 1) {
    bytes[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
  }
  return calculatePacketHash(bytes);
}
