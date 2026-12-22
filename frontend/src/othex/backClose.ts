import { useEffect, useRef } from 'react';

/**
 * Othex: the back button (or back gesture) closes the open sheet or dialog
 * instead of leaving the page.
 *
 * Opening one adds a history entry with the same address. Going back from it
 * closes the top sheet or dialog, and the rest of the app never sees that
 * back step. Closing it any other way removes the entry again, unless the user
 * already moved on to another page.
 */

interface Layer {
  token: string;
  close: () => void;
}

const stack: Layer[] = [];
let swallowPops = 0;
let installed = false;
let counter = 0;
const RELEASE_DELAY_MS = 300;

function stateToken(): string | undefined {
  const state = window.history.state as { othexLayer?: unknown } | null;
  return typeof state?.othexLayer === 'string' ? state.othexLayer : undefined;
}

function onPopState(event: PopStateEvent) {
  if (swallowPops > 0) {
    swallowPops -= 1;
    event.stopImmediatePropagation();
    return;
  }
  const top = stack[stack.length - 1];
  if (!top || stateToken() === top.token) return;
  // Back from the top layer's entry: close it (only the top one), and keep the
  // app's routers out of it.
  event.stopImmediatePropagation();
  stack.pop();
  top.close();
}

function install() {
  if (installed || typeof window === 'undefined') return;
  installed = true;
  // Capture: runs before the app's own popstate listeners on window.
  window.addEventListener('popstate', onPopState, { capture: true });
}

/** Push a layer; returns a function that removes it (call when it closes). */
export function pushBackLayer(close: () => void): () => void {
  if (typeof window === 'undefined') return () => {};
  install();
  counter += 1;
  const token = `layer-${Date.now().toString(36)}-${counter}`;
  const layer: Layer = { token, close };
  stack.push(layer);
  const prev = (window.history.state ?? {}) as Record<string, unknown>;
  window.history.pushState({ ...prev, othexLayer: token }, '', window.location.href);
  return () => {
    const i = stack.indexOf(layer);
    if (i === -1) return; // already closed by back
    stack.splice(i, 1);
    // Wait a moment: closing often comes with a navigation (a nav item, Settings).
    // If nothing moved on, step back off our entry quietly.
    window.setTimeout(() => {
      // The page (or a test's window) may be gone by now.
      if (typeof window === 'undefined' || stateToken() !== token) return;
      swallowPops += 1;
      window.history.back();
      // Don't swallow a later, real back if this pop never arrives.
      window.setTimeout(() => {
        swallowPops = 0;
      }, 600);
    }, RELEASE_DELAY_MS);
  };
}

/**
 * One page back. A sheet or dialog that closed a moment ago can still have its
 * entry on top (see RELEASE_DELAY_MS); that one has the same address, so a plain
 * back would stay on the page. It is stepped over.
 */
export function goBackOnePage(): void {
  const token = stateToken();
  const leftover = token !== undefined && !stack.some((layer) => layer.token === token);
  window.history.go(leftover ? -2 : -1);
}

/**
 * A navigation out of the open sheet or dialog (a destination in it).
 *
 * The layer's history entry is taken over by the navigation's first push (it
 * becomes a replace), so Back from the new page returns to where the layer was
 * opened, not to a copy of that page. A push made a moment later (from an
 * effect, like opening Settings) counts too. If nothing is pushed, the layer
 * steps back off its entry when it closes, as before.
 */
export function navigateFromLayer(navigate: () => void): void {
  const top = stack[stack.length - 1];
  if (typeof window === 'undefined' || !top || stateToken() !== top.token) {
    navigate();
    return;
  }
  const history = window.history;
  const realPush = history.pushState;
  const restore = () => {
    if (history.pushState === takeOver) history.pushState = realPush;
  };
  const takeOver = function (data: unknown, unused: string, url?: string | URL | null) {
    restore();
    if (stateToken() !== top.token) {
      realPush.call(history, data, unused, url);
      return;
    }
    const i = stack.indexOf(top);
    if (i !== -1) stack.splice(i, 1); // its entry is gone; release() has nothing to undo
    history.replaceState(data, unused, url);
  };
  history.pushState = takeOver;
  try {
    navigate();
  } finally {
    window.setTimeout(restore, RELEASE_DELAY_MS);
  }
}

/**
 * Close `onClose` when the user goes back while `open` is true.
 * Use for sheets and dialogs that are open/closed by state.
 */
export function useBackToClose(open: boolean, onClose: () => void): void {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) return;
    const release = pushBackLayer(() => closeRef.current());
    return release;
  }, [open]);
}

/** Close the top Radix layer the same way Escape does. */
export function closeTopLayerLikeEscape(): void {
  // On body, not the focused field, so inputs with their own Escape handling stay out of it.
  document.body.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true, cancelable: true })
  );
}

/** Tests only. */
export function _resetBackLayersForTests(): void {
  stack.length = 0;
  swallowPops = 0;
}
