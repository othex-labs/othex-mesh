import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  getNodeOrigin,
  getOthexRoute,
  installHistoryBridge,
  leaveNodePage,
  nodeBackLabel,
  nodeOriginFromHash,
  openNodePage,
  openOthexPage,
  resetOthexNavForTests,
} from '../navStore';

const RIDGE = 'AB'.repeat(32);
const FERN = 'cd'.repeat(32);

beforeEach(() => {
  resetOthexNavForTests();
  window.history.replaceState(null, '', '#');
  installHistoryBridge();
});

afterEach(() => {
  vi.restoreAllMocks();
  resetOthexNavForTests();
});

describe('node page origin', () => {
  it('reads the origin from the hash being left', () => {
    expect(nodeOriginFromHash('#map')).toBe('map');
    expect(nodeOriginFromHash('#map/focus/abc')).toBe('map');
    expect(nodeOriginFromHash('#raw')).toBe('packets');
    expect(nodeOriginFromHash('#channel/8B33/Public')).toBe('chat');
    expect(nodeOriginFromHash('#othex/network')).toBe('network');
    expect(nodeOriginFromHash('#othex/nodes')).toBe('nodes');
    expect(nodeOriginFromHash('#othex/radios')).toBe('radios');
    expect(nodeOriginFromHash('#visualizer')).toBe('visualizer');
    expect(nodeOriginFromHash('')).toBe('nodes');
  });

  it('opens from the map with "Back to map" and goes back one entry', () => {
    window.history.pushState(null, '', '#map');
    openNodePage(RIDGE);
    expect(window.location.hash).toBe(`#othex/node/${RIDGE.toLowerCase()}`);
    expect(getOthexRoute()).toEqual({ page: 'node', arg: RIDGE.toLowerCase() });
    const origin = getNodeOrigin();
    expect(origin).toEqual({ from: 'map', steps: 1 });
    expect(nodeBackLabel(origin)).toBe('Back to map');
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    leaveNodePage();
    expect(go).toHaveBeenCalledWith(-1);
  });

  it('keeps the first origin across node-to-node hops', () => {
    openOthexPage({ page: 'network' });
    openNodePage(RIDGE);
    openNodePage(FERN);
    expect(getNodeOrigin()).toEqual({ from: 'network', steps: 2 });
    expect(nodeBackLabel(getNodeOrigin())).toBe('Back to Network');
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    leaveNodePage();
    expect(go).toHaveBeenCalledWith(-2);
  });

  it('lets the caller name the origin, and routes openOthexPage node pages too', () => {
    window.history.pushState(null, '', '#contact/abcd/Ridge');
    openNodePage(RIDGE, 'repeater');
    expect(nodeBackLabel(getNodeOrigin())).toBe('Back to repeater');
    window.history.pushState(null, '', '#raw');
    openOthexPage({ page: 'node', arg: FERN });
    expect(getNodeOrigin()).toEqual({ from: 'packets', steps: 1 });
  });

  it('falls back to All nodes for a deep link', () => {
    window.history.replaceState(null, '', `#othex/node/${FERN}`);
    resetOthexNavForTests();
    installHistoryBridge();
    expect(getNodeOrigin()).toBeNull();
    expect(nodeBackLabel(null)).toBe('All nodes');
    openNodePage(RIDGE);
    expect(getNodeOrigin()).toBeNull();
    const go = vi.spyOn(window.history, 'go');
    leaveNodePage();
    expect(go).not.toHaveBeenCalled();
    expect(getOthexRoute()).toEqual({ page: 'nodes' });
  });

  it('ignores a malformed state', () => {
    window.history.replaceState({ othexNodeFrom: { from: 'elsewhere', steps: 1 } }, '', '#');
    expect(getNodeOrigin()).toBeNull();
    window.history.replaceState({ othexNodeFrom: { from: 'map', steps: 0 } }, '', '#');
    expect(getNodeOrigin()).toBeNull();
  });
});
