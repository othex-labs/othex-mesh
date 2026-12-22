import { afterEach, describe, expect, it } from 'vitest';

import {
  getLastViewedConversation,
  LAST_VIEWED_CONVERSATION_KEY,
  saveLastViewedConversation,
  VIEW_CONVERSATION_NAMES,
} from '../utils/lastViewedConversation';

afterEach(() => localStorage.removeItem(LAST_VIEWED_CONVERSATION_KEY));

function saved(value: unknown) {
  localStorage.setItem(LAST_VIEWED_CONVERSATION_KEY, JSON.stringify(value));
  return getLastViewedConversation();
}

describe('last viewed conversation names', () => {
  it('keeps the saved view names that browsers already store', () => {
    expect(VIEW_CONVERSATION_NAMES).toEqual({
      raw: 'Raw Packet Feed',
      map: 'Node Map',
      visualizer: 'Mesh Visualizer',
      search: 'Message Search',
      trace: 'Trace',
    });
    saveLastViewedConversation({ type: 'raw', id: 'raw', name: 'Raw Packet Feed' });
    expect(getLastViewedConversation()).toEqual({
      type: 'raw',
      id: 'raw',
      name: 'Raw Packet Feed',
    });
  });

  it('resolves names saved by older builds to the same views', () => {
    expect(saved({ type: 'map', id: 'map', name: 'Map View', mapFocusKey: 'ab12' })).toEqual({
      type: 'map',
      id: 'map',
      name: 'Node Map',
      mapFocusKey: 'ab12',
    });
    expect(saved({ type: 'visualizer', id: 'visualizer', name: 'Network Visualizer' })).toEqual({
      type: 'visualizer',
      id: 'visualizer',
      name: 'Mesh Visualizer',
    });
    expect(saved({ type: 'trace', id: 'trace', name: 'Route Trace' })).toEqual({
      type: 'trace',
      id: 'trace',
      name: 'Trace',
    });
    expect(saved({ type: 'raw', id: 'raw', name: 'Packets' })?.name).toBe('Raw Packet Feed');
  });

  it('leaves chat names alone', () => {
    expect(saved({ type: 'channel', id: 'C0FFEE', name: '#hiking' })).toEqual({
      type: 'channel',
      id: 'C0FFEE',
      name: '#hiking',
    });
  });
});
