import { afterEach, describe, expect, it, vi } from 'vitest';

import { playChime, playTestChime, resetChimeForTests } from '../sound/chime';

class FakeParam {
  value = 0;
  setValueAtTime = vi.fn();
  exponentialRampToValueAtTime = vi.fn();
}

class FakeNode {
  gain = new FakeParam();
  frequency = new FakeParam();
  type = '';
  connect = vi.fn();
  disconnect = vi.fn();
  start = vi.fn();
  stop = vi.fn();
}

const oscillators: FakeNode[] = [];

class FakeAudioContext {
  static created = 0;
  state: 'running' | 'suspended' = 'suspended';
  currentTime = 0;
  destination = {};
  constructor() {
    FakeAudioContext.created += 1;
  }
  resume = vi.fn(async () => {
    this.state = 'running';
  });
  createGain = () => new FakeNode();
  createBiquadFilter = () => new FakeNode();
  createOscillator = () => {
    const node = new FakeNode();
    oscillators.push(node);
    return node;
  };
}

function setActivation(active: boolean) {
  Object.defineProperty(navigator, 'userActivation', {
    configurable: true,
    value: { hasBeenActive: active },
  });
}

afterEach(() => {
  resetChimeForTests(null);
  oscillators.length = 0;
  FakeAudioContext.created = 0;
  vi.unstubAllGlobals();
});

describe('chime', () => {
  it('stays quiet, without errors, before the first tap', () => {
    vi.stubGlobal('AudioContext', FakeAudioContext);
    setActivation(false);
    expect(playChime('normal', 0.6)).toBe(false);
    expect(FakeAudioContext.created).toBe(0);
  });

  it('plays a one-note sound and a brighter two-note sound', () => {
    const ctx = new FakeAudioContext();
    ctx.state = 'running';
    resetChimeForTests(ctx as unknown as AudioContext);
    expect(playChime('normal', 0.6)).toBe(true);
    const normal = oscillators.length;
    expect(playChime('important', 0.6)).toBe(true);
    const important = oscillators.length - normal;
    expect(normal).toBe(3); // one note, three partials
    expect(important).toBe(8); // two notes, four partials
    expect(playChime('normal', 0)).toBe(false);
  });

  it('the Test button unlocks sound', async () => {
    vi.stubGlobal('AudioContext', FakeAudioContext);
    setActivation(false);
    expect(await playTestChime('important', 0.5)).toBe(true);
    expect(FakeAudioContext.created).toBe(1);
    expect(oscillators.length).toBeGreaterThan(0);
  });

  it('a suspended context does not chime late', async () => {
    const ctx = new FakeAudioContext();
    resetChimeForTests(ctx as unknown as AudioContext);
    expect(playChime('normal', 0.6)).toBe(false);
    expect(ctx.resume).toHaveBeenCalled();
    await Promise.resolve();
    await Promise.resolve();
    // resumed right away, so the chime still plays
    expect(oscillators.length).toBe(3);
  });
});
