import { describe, expect, it, vi } from 'vitest';

import type { RawPacket } from '../types';
import {
  createRawPacketDecodeCache,
  decodeRawPacketRow,
  packetEmptyState,
  type RawPacketRowInfo,
} from '../utils/rawPacketFeed';

function createPacket(overrides: Partial<RawPacket> = {}): RawPacket {
  return {
    id: 1,
    observation_id: 1,
    timestamp: 1_700_000_000,
    data: '000000000000',
    payload_type: 'REQ',
    snr: 4.5,
    rssi: -90,
    decrypted: false,
    decrypted_info: null,
    ...overrides,
  };
}

describe('packetEmptyState', () => {
  it('returns null when any packet matches', () => {
    expect(packetEmptyState(10, 3, false)).toBeNull();
    expect(packetEmptyState(1, 1, false)).toBeNull();
  });

  it('says waiting when the buffer is empty', () => {
    expect(packetEmptyState(0, 0, false)).toBe('waiting');
  });

  it('says all types hidden when every type filter is off, even before traffic', () => {
    expect(packetEmptyState(25, 0, true)).toBe('all-hidden');
    expect(packetEmptyState(0, 0, true)).toBe('all-hidden');
  });

  it('says no match when filters or search leave nothing', () => {
    expect(packetEmptyState(25, 0, false)).toBe('no-match');
  });
});

describe('createRawPacketDecodeCache', () => {
  const fakeInfo: RawPacketRowInfo = {
    summary: 'Advert: Ridge Relay',
    routeType: 'Flood',
    payloadType: 'Advert',
    sender: 'Ridge Relay',
  };

  it('decodes each packet once', () => {
    const decode = vi.fn(() => fakeInfo);
    const cache = createRawPacketDecodeCache(undefined, decode);
    const packet = createPacket();

    expect(cache.get(packet)).toBe(fakeInfo);
    expect(cache.get(packet)).toBe(fakeInfo);
    cache.get(packet);

    expect(decode).toHaveBeenCalledTimes(1);
  });

  it('decodes distinct packets separately and passes the decoder options through', () => {
    const decode = vi.fn(() => fakeInfo);
    const options = { attemptDecryption: true } as never;
    const cache = createRawPacketDecodeCache(options, decode);
    const a = createPacket({ id: 1, observation_id: 1 });
    const b = createPacket({ id: 2, observation_id: 2 });

    cache.get(a);
    cache.get(b);
    cache.get(a);

    expect(decode).toHaveBeenCalledTimes(2);
    expect(decode).toHaveBeenNthCalledWith(1, a, options);
    expect(decode).toHaveBeenNthCalledWith(2, b, options);
  });

  it('keeps separate caches apart (new channel keys mean a fresh cache)', () => {
    const decode = vi.fn(() => fakeInfo);
    const packet = createPacket();

    createRawPacketDecodeCache(undefined, decode).get(packet);
    createRawPacketDecodeCache(undefined, decode).get(packet);

    expect(decode).toHaveBeenCalledTimes(2);
  });

  it('really decodes with the default decoder', () => {
    const cache = createRawPacketDecodeCache();
    const info = cache.get(createPacket());

    expect(info).toEqual(decodeRawPacketRow(createPacket()));
    expect(info.routeType).toBe('TransportFlood');
    expect(typeof info.summary).toBe('string');
  });

  it('marks undecodable packets as Unknown with no sender', () => {
    const info = decodeRawPacketRow(createPacket({ data: 'zz' }));

    expect(info.payloadType).toBe('Unknown');
    expect(info.sender).toBeNull();
  });

  it('prefers the server-decrypted sender name', () => {
    const info = decodeRawPacketRow(
      createPacket({
        decrypted: true,
        decrypted_info: {
          channel_name: '#harbor',
          sender: 'Harbor Desk',
          channel_key: null,
          contact_key: null,
          sender_timestamp: null,
          message: null,
        },
      })
    );

    expect(info.sender).toBe('Harbor Desk');
  });
});
