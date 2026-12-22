import { describe, expect, it } from 'vitest';

import { EMPTY_PACKET_HASH, packetHashFromHex } from '../utils/packetHash';

// Synthetic group text (flood, no path): channel hash A7, MAC 5C3E and two made-up
// 16-byte cipher blocks. No real packet, key or sender.
const GROUP_TEXT =
  '1500' + 'A7' + '5C3E' + '00112233445566778899AABBCCDDEEFF' + 'F0E1D2C3B4A5968778695A4B3C2D1E0F';

// Expected hashes come from app/path_utils.calculate_packet_hash on the server.
const VECTORS: Array<[string, string, string]> = [
  ['group text, flood, no path', GROUP_TEXT, '943595AE4A0D6D38'],
  // Hops do not change the hash: every copy of a packet shares it.
  ['group text with two 1-byte hops', '1502A1B2' + GROUP_TEXT.slice(4), '943595AE4A0D6D38'],
  ['trace, direct, path byte 0x03', '2603AABBCC0102030405060708090A', 'D1D595F856F15B66'],
  ['trace, 2-byte hashes (path byte 0x42)', '2642AABBCCDD11223344', 'DD66C254EDC18F1D'],
  ['transport flood (route 0) with codes', '103412000001EEDEADBEEF', '7C7E12F3F9673C0A'],
  ['transport direct (route 3), 2-byte hash', '1B7856341241A1A2A3CAFE', '96192CD264453B36'],
  ['transport direct (route 3), 3-byte hash', '1B7856341281A1A2A3CAFE', '0591B6B664F3C774'],
  ['reserved hash mode 3', '15C1AA00', EMPTY_PACKET_HASH],
  ['path longer than 64 bytes', '157F' + '00'.repeat(200), EMPTY_PACKET_HASH],
  ['no payload after path', '1501AA', EMPTY_PACKET_HASH],
  ['one byte only', '15', EMPTY_PACKET_HASH],
  ['empty', '', EMPTY_PACKET_HASH],
];

describe('packetHashFromHex', () => {
  it.each(VECTORS)('matches the server for %s', (_name, hex, expected) => {
    expect(packetHashFromHex(hex)).toBe(expected);
  });

  it('reads lower-case hex and gives "0" x 16 for text that is not hex', () => {
    expect(packetHashFromHex('2603aabbcc0102030405060708090a')).toBe('D1D595F856F15B66');
    expect(packetHashFromHex('26 03 AA BB CC 01 02 03 04 05 06 07 08 09 0A')).toBe(
      'D1D595F856F15B66'
    );
    expect(packetHashFromHex('zz')).toBe(EMPTY_PACKET_HASH);
    expect(packetHashFromHex('150')).toBe(EMPTY_PACKET_HASH);
  });
});
