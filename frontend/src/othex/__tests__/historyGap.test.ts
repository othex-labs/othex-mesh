import { describe, expect, it, vi } from 'vitest';

import { fillHistoryGap, mergeById, newestCursor, type Cursor } from '../chat/historyGap';
import { ConversationMessageCache } from '../../hooks/useConversationMessages';
import type { Message } from '../../types';

function m(id: number, acked = 0): Message {
  return {
    id,
    type: 'CHAN',
    conversation_key: 'K',
    text: `S: ${id}`,
    received_at: 1000 + id,
    acked,
    outgoing: false,
  } as unknown as Message;
}
const range = (a: number, b: number) => Array.from({ length: b - a + 1 }, (_, i) => m(a + i));

/** A fake server with messages 1..total and the real forward cursor. */
function server(total: number) {
  const all = range(1, total);
  return vi.fn(async (c: Cursor) =>
    all
      .filter((x) => x.received_at > c.after || (x.received_at === c.after && x.id > c.after_id))
      .slice(0, 5)
  );
}

describe('history gap after a reconnect', () => {
  it('pages forward from the last held message until it meets the newest page', async () => {
    const fetchAfter = server(40);
    const held = range(1, 10);
    const latest = range(31, 40).reverse(); // newest page comes newest first
    const out = await fillHistoryGap(held, latest, fetchAfter, { pageSize: 5 });
    expect(out.dropOlder).toBe(false);
    expect(out.fetched.map((x) => x.id)).toEqual(range(11, 40).map((x) => x.id));
    expect(fetchAfter.mock.calls[0][0]).toEqual({ after: 1010, after_id: 10 });
  });

  it('does nothing when the held run already reaches the newest page', async () => {
    const fetchAfter = server(40);
    const out = await fillHistoryGap(range(1, 35), range(31, 40), fetchAfter, { pageSize: 5 });
    expect(fetchAfter).not.toHaveBeenCalled();
    expect(out.fetched).toHaveLength(10);
  });

  it('does nothing when the newest page is short (it holds everything)', async () => {
    const fetchAfter = server(40);
    await fillHistoryGap(range(1, 3), range(38, 40), fetchAfter, { pageSize: 5 });
    expect(fetchAfter).not.toHaveBeenCalled();
  });

  it('gives up past the page cap and drops the older run instead of showing a hole', async () => {
    const fetchAfter = server(400);
    const out = await fillHistoryGap(range(1, 5), range(391, 400), fetchAfter, {
      pageSize: 5,
      maxPages: 3,
    });
    expect(out.dropOlder).toBe(true);
    expect(out.fetched.map((x) => x.id)).toEqual(range(391, 400).map((x) => x.id));
  });

  it('two disconnects: a live arrival after the first is not taken as proof the history before it is whole', async () => {
    // Held 1-10, missed 11-29 while away, got 30 live, missed 31-35, newest page 36-40.
    const fetchAfter = server(40);
    const held = [...range(1, 10), m(30)];
    const latest = range(36, 40).reverse();
    const out = await fillHistoryGap(held, latest, fetchAfter, {
      pageSize: 5,
      from: { after: 1010, after_id: 10 },
    });
    expect(fetchAfter.mock.calls[0][0]).toEqual({ after: 1010, after_id: 10 });
    expect(out.dropOlder).toBe(false);
    expect(out.fetched.map((x) => x.id)).toEqual(range(11, 40).map((x) => x.id));
  });

  it('a held run reaching into the newest page past a hole is still filled', async () => {
    const fetchAfter = server(40);
    const held = [...range(1, 10), ...range(33, 37)];
    const out = await fillHistoryGap(held, range(36, 40), fetchAfter, {
      pageSize: 5,
      from: { after: 1010, after_id: 10 },
    });
    expect(out.fetched.map((x) => x.id)).toEqual(range(11, 40).map((x) => x.id));
  });

  it('the cache marks where trust ends when the connection comes back, and keeps it', () => {
    const cache = new ConversationMessageCache();
    cache.set('K', { messages: range(1, 10), hasOlderMessages: false });
    expect(cache.get('K')?.gapAfter).toBeNull();
    cache.markReconnected();
    cache.addMessage('K', m(30));
    cache.markReconnected(); // a second drop keeps the older boundary
    expect(cache.get('K')?.gapAfter).toEqual({ after: 1010, after_id: 10 });
    expect(newestCursor(cache.get('K')!.messages)).toEqual({ after: 1030, after_id: 30 });
  });

  it('merges by id, oldest first, keeping the higher echo count', () => {
    const merged = mergeById([m(2, 3), m(1)], [m(2, 1), m(3)]);
    expect(merged.map((x) => [x.id, x.acked])).toEqual([
      [1, 0],
      [2, 3],
      [3, 0],
    ]);
  });
});
