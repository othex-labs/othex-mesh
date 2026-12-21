import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';

import {
  channelRef,
  findChannelByRef,
  hideChannelKeys,
  isChannelRef,
  sha256Hex,
} from '../channelRef';
import { loginUrl } from '../session';
import { resolveChannelFromHashToken } from '../../utils/urlHash';
import type { Channel } from '../../types';

const KEY = '8B3387E9C5CDEA6AC9E5EDBAA115CD72';
const nodeSha = (s: string) => createHash('sha256').update(s, 'utf8').digest('hex');

describe('sha256Hex', () => {
  it('matches the standard vectors and Node across block sizes', () => {
    expect(sha256Hex('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
    expect(sha256Hex('abc')).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    );
    for (const n of [55, 56, 63, 64, 65, 119, 120, 200]) {
      const text = 'x'.repeat(n);
      expect(sha256Hex(text)).toBe(nodeSha(text));
    }
    expect(sha256Hex('Ünïcode ⚡ #chan')).toBe(nodeSha('Ünïcode ⚡ #chan'));
  });
});

describe('channelRef', () => {
  it('is ref- plus the first 8 hex of SHA-256 over the key in upper case', () => {
    const ref = channelRef(KEY.toLowerCase());
    expect(ref).toBe('ref-' + nodeSha(KEY).slice(0, 8));
    expect(ref).toBe(channelRef(KEY));
    expect(isChannelRef(ref)).toBe(true);
    expect(isChannelRef(KEY)).toBe(false);
  });

  it('swaps channel keys but leaves contact public keys and short ids', () => {
    const pub = 'ab'.repeat(32);
    expect(hideChannelKeys(`/#channel/${KEY}/test`)).toBe(`/#channel/${channelRef(KEY)}/test`);
    expect(hideChannelKeys(`meshcore-channel-${KEY.toLowerCase()}`)).toBe(
      `meshcore-channel-${channelRef(KEY)}`
    );
    expect(hideChannelKeys(`/#contact/${pub}/Bob`)).toBe(`/#contact/${pub}/Bob`);
    expect(hideChannelKeys('/#othex/map')).toBe('/#othex/map');
  });

  it('maps a ref back to its channel when a link is opened', () => {
    const channels = [
      { key: '00'.repeat(16), name: 'Public' },
      { key: KEY, name: '#test' },
    ] as Channel[];
    expect(findChannelByRef(channelRef(KEY), channels)?.name).toBe('#test');
    expect(resolveChannelFromHashToken(channelRef(KEY), channels)?.key).toBe(KEY);
    expect(resolveChannelFromHashToken('ref-00000000', channels)).toBeNull();
    // keys and legacy names still resolve as before
    expect(resolveChannelFromHashToken(KEY.toLowerCase(), channels)?.key).toBe(KEY);
    expect(resolveChannelFromHashToken('test', channels)?.key).toBe(KEY);
  });

  it('keeps keys out of the sign-out login link too', () => {
    const url = loginUrl({ pathname: '/', search: '', hash: `#channel/${KEY}/test` });
    expect(url).not.toContain(KEY);
    expect(decodeURIComponent(url.split('next=')[1])).toBe(`/#channel/${channelRef(KEY)}/test`);
  });
});
