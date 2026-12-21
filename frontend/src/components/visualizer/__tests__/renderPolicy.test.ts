import { describe, expect, it } from 'vitest';

import {
  IDLE_FPS,
  capPixelRatio,
  isRenderPaused,
  isSceneActive,
  shouldRenderFrame,
  type FrameDecisionInput,
} from '../renderPolicy';
import { visualizerSheetReducer } from '../sheetState';

describe('capPixelRatio', () => {
  it('caps at 1.5 on small screens', () => {
    expect(capPixelRatio(3, 374)).toBe(1.5);
    expect(capPixelRatio(2, 639)).toBe(1.5);
    expect(capPixelRatio(1, 374)).toBe(1);
  });

  it('caps at 2 on wider screens', () => {
    expect(capPixelRatio(3, 1280)).toBe(2);
    expect(capPixelRatio(2, 640)).toBe(2);
    expect(capPixelRatio(1.25, 1280)).toBe(1.25);
  });

  it('falls back to 1 for missing or broken ratios', () => {
    expect(capPixelRatio(Number.NaN, 1280)).toBe(1);
    expect(capPixelRatio(0, 374)).toBe(1);
    expect(capPixelRatio(-2, 374)).toBe(1);
  });

  it('treats an unknown width as a wide screen', () => {
    expect(capPixelRatio(3, 0)).toBe(2);
  });
});

describe('isSceneActive', () => {
  const quiet = { particleCount: 0, interacting: false, autoOrbit: false, reducedMotion: false };

  it('is idle when nothing moves', () => {
    expect(isSceneActive(quiet)).toBe(false);
  });

  it('is active with packets in flight, orbit or interaction', () => {
    expect(isSceneActive({ ...quiet, particleCount: 3 })).toBe(true);
    expect(isSceneActive({ ...quiet, autoOrbit: true })).toBe(true);
    expect(isSceneActive({ ...quiet, interacting: true })).toBe(true);
  });

  it('ignores packets and orbit under reduced motion but keeps interaction', () => {
    expect(isSceneActive({ ...quiet, reducedMotion: true, particleCount: 3 })).toBe(false);
    expect(isSceneActive({ ...quiet, reducedMotion: true, autoOrbit: true })).toBe(false);
    expect(isSceneActive({ ...quiet, reducedMotion: true, interacting: true })).toBe(true);
  });
});

describe('shouldRenderFrame', () => {
  const base: FrameDecisionInput = {
    pageHidden: false,
    offscreen: false,
    reducedMotion: false,
    particleCount: 0,
    interacting: false,
    autoOrbit: false,
    now: 10_000,
    lastRenderAt: 9_990,
  };
  const idleGap = 1000 / IDLE_FPS;

  it('never renders while the page is hidden or the canvas is offscreen', () => {
    expect(shouldRenderFrame({ ...base, pageHidden: true, interacting: true })).toBe(false);
    expect(shouldRenderFrame({ ...base, offscreen: true, particleCount: 5 })).toBe(false);
    expect(shouldRenderFrame({ ...base, offscreen: true, lastRenderAt: 0 })).toBe(false);
    expect(isRenderPaused({ pageHidden: true, offscreen: false })).toBe(true);
    expect(isRenderPaused({ pageHidden: false, offscreen: true })).toBe(true);
    expect(isRenderPaused({ pageHidden: false, offscreen: false })).toBe(false);
  });

  it('always draws the first frame', () => {
    expect(shouldRenderFrame({ ...base, lastRenderAt: 0 })).toBe(true);
  });

  it('renders every frame while something moves', () => {
    expect(shouldRenderFrame({ ...base, particleCount: 1 })).toBe(true);
    expect(shouldRenderFrame({ ...base, interacting: true })).toBe(true);
    expect(shouldRenderFrame({ ...base, autoOrbit: true })).toBe(true);
  });

  it('throttles to the idle frame rate when nothing moves', () => {
    expect(shouldRenderFrame({ ...base, now: 10_000, lastRenderAt: 10_000 - idleGap + 5 })).toBe(
      false
    );
    expect(shouldRenderFrame({ ...base, now: 10_000, lastRenderAt: 10_000 - idleGap })).toBe(true);
    expect(shouldRenderFrame({ ...base, now: 10_000, lastRenderAt: 9_000 })).toBe(true);
  });

  it('throttles under reduced motion even with packets or orbit', () => {
    const reduced = { ...base, reducedMotion: true, particleCount: 4, autoOrbit: true };
    expect(shouldRenderFrame(reduced)).toBe(false);
    expect(shouldRenderFrame({ ...reduced, lastRenderAt: 10_000 - idleGap })).toBe(true);
    expect(shouldRenderFrame({ ...reduced, interacting: true })).toBe(true);
  });

  it('honors a custom idle frame rate', () => {
    expect(shouldRenderFrame({ ...base, idleFps: 10, lastRenderAt: 10_000 - 60 })).toBe(false);
    expect(shouldRenderFrame({ ...base, idleFps: 10, lastRenderAt: 10_000 - 100 })).toBe(true);
  });
});

describe('visualizerSheetReducer', () => {
  it('opens one sheet at a time', () => {
    let state = visualizerSheetReducer(null, { type: 'open', sheet: 'controls' });
    expect(state).toBe('controls');
    state = visualizerSheetReducer(state, { type: 'open', sheet: 'legend' });
    expect(state).toBe('legend');
    state = visualizerSheetReducer(state, { type: 'select-node', nodeId: 'abc' });
    expect(state).toBe('node');
    state = visualizerSheetReducer(state, { type: 'open', sheet: 'controls' });
    expect(state).toBe('controls');
  });

  it('toggles a sheet closed and switches between sheets', () => {
    expect(visualizerSheetReducer('controls', { type: 'toggle', sheet: 'controls' })).toBeNull();
    expect(visualizerSheetReducer('node', { type: 'toggle', sheet: 'controls' })).toBe('controls');
    expect(visualizerSheetReducer(null, { type: 'toggle', sheet: 'legend' })).toBe('legend');
  });

  it('closes everything', () => {
    expect(visualizerSheetReducer('legend', { type: 'close' })).toBeNull();
    expect(visualizerSheetReducer(null, { type: 'close' })).toBeNull();
  });

  it('closes the node sheet when the node is let go, but leaves other sheets alone', () => {
    expect(visualizerSheetReducer('node', { type: 'select-node', nodeId: null })).toBeNull();
    expect(visualizerSheetReducer('controls', { type: 'select-node', nodeId: null })).toBe(
      'controls'
    );
    expect(visualizerSheetReducer(null, { type: 'select-node', nodeId: null })).toBeNull();
  });
});
