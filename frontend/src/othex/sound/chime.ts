// Othex: the message chime, made with WebAudio (no sound files).
//
// Browsers only let a page make sound after the person has tapped or typed in
// it. The AudioContext is therefore created and resumed on the first tap or
// key press, and resumed again on later ones if the browser suspended it (a
// phone does that when the app goes to the background). Until then a chime is
// skipped quietly: nothing is logged.

export type ChimeKind = 'normal' | 'important';

type AudioContextCtor = typeof AudioContext;

let ctx: AudioContext | null = null;
let unlockInstalled = false;

function audioCtor(): AudioContextCtor | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as {
    AudioContext?: AudioContextCtor;
    webkitAudioContext?: AudioContextCtor;
  };
  return w.AudioContext ?? w.webkitAudioContext ?? null;
}

function hasUserActivation(): boolean {
  const ua = (navigator as Navigator & { userActivation?: { hasBeenActive?: boolean } })
    .userActivation;
  return ua?.hasBeenActive === true;
}

function ensureContext(): AudioContext | null {
  if (ctx) return ctx;
  const Ctor = audioCtor();
  if (!Ctor) return null;
  try {
    ctx = new Ctor({ latencyHint: 'interactive' });
  } catch {
    ctx = null;
  }
  return ctx;
}

function resumeQuietly(c: AudioContext) {
  if (c.state === 'running') return;
  try {
    void c.resume().catch(() => {});
  } catch {
    // older engines throw instead of rejecting
  }
}

/** Unlock sound on the first tap or key press (and keep it unlocked). Safe to call often. */
export function installAudioUnlock(): void {
  if (unlockInstalled || typeof window === 'undefined') return;
  unlockInstalled = true;
  const unlock = () => {
    const c = ensureContext();
    if (c) resumeQuietly(c);
  };
  const opts: AddEventListenerOptions = { capture: true, passive: true };
  window.addEventListener('pointerdown', unlock, opts);
  window.addEventListener('keydown', unlock, opts);
  window.addEventListener('touchend', unlock, opts);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && ctx) resumeQuietly(ctx);
  });
}

export function soundUnlocked(): boolean {
  return ctx?.state === 'running';
}

/** This tab may be able to play a chime now (it has sound, or a tap that allows it). */
export function soundAvailable(): boolean {
  return (!!ctx && ctx.state !== 'closed') || hasUserActivation();
}

interface Overtone {
  ratio: number;
  gain: number;
}

interface Note {
  freq: number;
  at: number;
  length: number;
  peak: number;
}

// Soft glass-bell timbre: a sine with two quiet overtones.
const SOFT: Overtone[] = [
  { ratio: 1, gain: 1 },
  { ratio: 2, gain: 0.18 },
  { ratio: 3, gain: 0.05 },
];

// Brighter: stronger overtones and a second, higher note.
const BRIGHT: Overtone[] = [
  { ratio: 1, gain: 1 },
  { ratio: 2, gain: 0.32 },
  { ratio: 3, gain: 0.12 },
  { ratio: 4.2, gain: 0.04 },
];

export const CHIMES: Record<ChimeKind, { notes: Note[]; partials: Overtone[]; cutoff: number }> = {
  // one soft note, G5
  normal: { notes: [{ freq: 784, at: 0, length: 0.9, peak: 0.55 }], partials: SOFT, cutoff: 3200 },
  // a quick rising pair, C6 then G6
  important: {
    notes: [
      { freq: 1046.5, at: 0, length: 0.45, peak: 0.5 },
      { freq: 1568, at: 0.12, length: 0.8, peak: 0.55 },
    ],
    partials: BRIGHT,
    cutoff: 6500,
  },
};

function scheduleChime(c: AudioContext, kind: ChimeKind, volume: number) {
  const spec = CHIMES[kind];
  const start = c.currentTime + 0.01;
  const master = c.createGain();
  // perceived loudness grows with the square of the slider
  master.gain.value = Math.max(0, Math.min(1, volume)) ** 2 * 0.6;
  const filter = c.createBiquadFilter();
  filter.type = 'lowpass';
  filter.frequency.value = spec.cutoff;
  filter.connect(master);
  master.connect(c.destination);

  let end = start;
  for (const note of spec.notes) {
    const t0 = start + note.at;
    const t1 = t0 + note.length;
    end = Math.max(end, t1);
    for (const partial of spec.partials) {
      const osc = c.createOscillator();
      osc.type = 'sine';
      osc.frequency.value = note.freq * partial.ratio;
      const env = c.createGain();
      const peak = Math.max(0.0002, note.peak * partial.gain);
      env.gain.setValueAtTime(0.0001, t0);
      env.gain.exponentialRampToValueAtTime(peak, t0 + 0.012);
      // overtones fade sooner than the base tone, like a struck bell
      env.gain.exponentialRampToValueAtTime(0.0001, t0 + note.length / partial.ratio ** 0.5);
      osc.connect(env);
      env.connect(filter);
      osc.start(t0);
      osc.stop(t1 + 0.05);
    }
  }
  window.setTimeout(
    () => {
      try {
        master.disconnect();
      } catch {
        // already gone
      }
    },
    (end - c.currentTime + 0.3) * 1000
  );
}

/**
 * Play a chime now. Returns false (without logging) when the browser has not
 * allowed sound yet.
 */
export function playChime(kind: ChimeKind, volume: number): boolean {
  if (volume <= 0) return false;
  const c = ctx ?? (hasUserActivation() ? ensureContext() : null);
  if (!c) return false;
  if (c.state !== 'running') {
    // suspended (e.g. a phone put the app in the background): play once it
    // resumes, if that happens soon; a stale chime is worse than none
    const asked = Date.now();
    try {
      void c
        .resume()
        .then(() => {
          if (Date.now() - asked < 1000 && c.state === 'running') scheduleChime(c, kind, volume);
        })
        .catch(() => {});
    } catch {
      // older engines throw instead of rejecting
    }
    return false;
  }
  try {
    scheduleChime(c, kind, volume);
    return true;
  } catch {
    return false;
  }
}

/** For the Test button: a tap is a user gesture, so this also unlocks sound. */
export async function playTestChime(kind: ChimeKind, volume: number): Promise<boolean> {
  const c = ensureContext();
  if (!c) return false;
  if (c.state !== 'running') {
    try {
      await c.resume();
    } catch {
      return false;
    }
  }
  return playChime(kind, volume);
}

/** Tests only. */
export function resetChimeForTests(context: AudioContext | null = null): void {
  ctx = context;
}
