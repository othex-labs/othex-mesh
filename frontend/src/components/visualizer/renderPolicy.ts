/**
 * Pure render-cost rules for the 3D visualizer. No WebGL here, so they are unit tested.
 */

/** Below this viewport width we treat the screen as small and cap the pixel ratio harder. */
export const SMALL_SCREEN_MAX_WIDTH = 640;
/** Pixel ratio cap on small screens. */
export const SMALL_SCREEN_PIXEL_RATIO_CAP = 1.5;
/** Pixel ratio cap everywhere else. */
export const PIXEL_RATIO_CAP = 2;
/** Frame rate while nothing moves (no packets in flight, no interaction, no orbit). */
export const IDLE_FPS = 24;
/** Keep the full frame rate this long after the camera stops moving (damping tail). */
export const INTERACTION_TAIL_MS = 1200;
/** Keep the full frame rate this long after a mouse move over the canvas (hover feedback). */
export const HOVER_TAIL_MS = 300;

/** Renderer pixel ratio: never above 1.5 on small screens, never above 2 elsewhere. */
export function capPixelRatio(devicePixelRatio: number, viewportWidth: number): number {
  const ratio = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? devicePixelRatio : 1;
  const small = viewportWidth > 0 && viewportWidth < SMALL_SCREEN_MAX_WIDTH;
  return Math.min(ratio, small ? SMALL_SCREEN_PIXEL_RATIO_CAP : PIXEL_RATIO_CAP);
}

export interface SceneActivity {
  /** Packets currently animating along links. */
  particleCount: number;
  /** The camera is being dragged, or is still settling after a drag / hover. */
  interacting: boolean;
  /** "Orbit the mesh" is on. */
  autoOrbit: boolean;
  /** The user asked for reduced motion: no orbit, no packet animation. */
  reducedMotion: boolean;
}

/** Something on screen is moving, so it deserves the full frame rate. */
export function isSceneActive({
  particleCount,
  interacting,
  autoOrbit,
  reducedMotion,
}: SceneActivity): boolean {
  if (interacting) return true;
  if (reducedMotion) return false;
  return particleCount > 0 || autoOrbit;
}

export interface FrameDecisionInput extends SceneActivity {
  /** document.visibilityState is 'hidden'. */
  pageHidden: boolean;
  /** The canvas is scrolled away, in a hidden tab, or fully covered. */
  offscreen: boolean;
  /** Timestamp of this animation frame (ms). */
  now: number;
  /** Timestamp of the last frame we actually drew (ms); 0 if never. */
  lastRenderAt: number;
  idleFps?: number;
}

/** Nothing can be seen, so stop the render loop entirely until it can. */
export function isRenderPaused({
  pageHidden,
  offscreen,
}: Pick<FrameDecisionInput, 'pageHidden' | 'offscreen'>): boolean {
  return pageHidden || offscreen;
}

/** Draw this frame? Full rate while something moves, IDLE_FPS otherwise, never while unseen. */
export function shouldRenderFrame(input: FrameDecisionInput): boolean {
  if (isRenderPaused(input)) return false;
  if (input.lastRenderAt <= 0) return true;
  if (isSceneActive(input)) return true;
  const fps = input.idleFps && input.idleFps > 0 ? input.idleFps : IDLE_FPS;
  // 1 ms slack absorbs frame-timestamp jitter.
  return input.now - input.lastRenderAt >= 1000 / fps - 1;
}
