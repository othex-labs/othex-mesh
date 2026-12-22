import { toast } from '../components/ui/sonner';
import { hideChannelKeys } from './channelRef';

/** Othex: shared reactions to API errors, called from the central fetch path in api.ts. */

export const READ_ONLY_TOAST_ID = 'othex-read-only';
export const PROTECTED_TOAST_ID = 'othex-protected';
export const LOGIN_REQUIRED_DETAIL = 'Login required';
export const LOGIN_PATH = './othex/login';

let redirecting = false;

const READ_ONLY_RE = /read-only|listen only/i;

// Protected radio: the server keeps the radio's own contacts and channels.
const PROTECTED_RE = /protected/i;
// Stricter match for folding red toasts, so unrelated text ("password protected") stays.
const PROTECTED_FOLD_RE = /protected on the server|OTHEX_PROTECT_RADIO/i;

/** What the header's Reconnect says when the bridge stays silent. */
export const BRIDGE_NO_ANSWER =
  'The radio bridge did not answer. Check that the bridge is running and the radio is on.';

// Sentences meant for the server log, not for people.
const LOG_SENTENCE_RE =
  /\s*(?:Further [^.]*?(?:will be )?logged only[^.]*\.?|[^.]*?see the server log[^.]*\.?)/gi;

/**
 * Plain words for an error text from the server: drops "[Errno 111]" style codes,
 * log-only sentences and raw socket tuples. Returns '' when nothing useful is left.
 */
export function friendlyErrorText(text: unknown): string {
  if (typeof text !== 'string') return '';
  let out = text
    .replace(/\[Errno\s*-?\d+\]\s*/gi, '')
    .replace(LOG_SENTENCE_RE, '')
    .replace(/Connect call failed\s*\([^)]*\)/gi, 'Could not connect')
    .replace(/\bConnection refused\b/gi, 'The connection was refused')
    .replace(/\s+/g, ' ')
    .trim();
  out = out.replace(/^[:;,.\s-]+/, '').replace(/\s*[:;,]$/, '');
  if (out && /^[a-z]/.test(out)) out = out[0].toUpperCase() + out.slice(1);
  return out;
}

function isReadOnlyText(value: unknown): boolean {
  return typeof value === 'string' && READ_ONLY_RE.test(value);
}

function isProtectedText(value: unknown): boolean {
  return typeof value === 'string' && PROTECTED_FOLD_RE.test(value);
}

/**
 * Core callers also show a red error toast with the same 409 detail. The calm
 * "Listen only" or "Protected" toast already explains it, so fold those into one toast.
 */
let errorToastWrapped = false;
export function installReadOnlyToastFold(): void {
  if (errorToastWrapped) return;
  errorToastWrapped = true;
  const original = toast.error;
  const folded = ((message: unknown, data?: { description?: unknown }) => {
    if (isReadOnlyText(message) || isReadOnlyText(data?.description)) {
      return READ_ONLY_TOAST_ID;
    }
    if (isProtectedText(message) || isProtectedText(data?.description)) {
      return PROTECTED_TOAST_ID;
    }
    // Othex: plain words for anything else ("[Errno N]" and log-only sentences go)
    const cleanMessage =
      typeof message === 'string' ? friendlyErrorText(message) || message : message;
    let cleanData: unknown = data;
    if (data && typeof data.description === 'string') {
      const description = friendlyErrorText(data.description);
      cleanData = { ...data, description: description || undefined };
    }
    return (original as (m: unknown, d?: unknown) => string | number)(cleanMessage, cleanData);
  }) as typeof toast.error;
  toast.error = folded;
}

/** The server's reason as text. A refused value comes as a list of objects, one per value. */
export function othexDetailText(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (!Array.isArray(detail)) return JSON.stringify(detail);
  const said = detail.map((d) => (d as { msg?: unknown } | null)?.msg).filter(Boolean);
  return said.map((m) => String(m).replace(/^Value error, /, '')).join('. ') || 'Not accepted';
}

export function othexHandleApiError(status: number, detail: string): void {
  // Installed on the first 409 (api.ts calls this before the caller's red toast),
  // so importing this module alone never patches toast.error.
  if (status === 409) installReadOnlyToastFold();
  if (status === 409 && /read-only/i.test(detail)) {
    toast('Listen only', {
      id: READ_ONLY_TOAST_ID,
      description: 'The radio is connected read-only, so sending and radio changes are off.',
    });
    return;
  }
  if (status === 409 && PROTECTED_RE.test(detail)) {
    toast('Protected', {
      id: PROTECTED_TOAST_ID,
      description:
        "The server keeps the radio's own contacts and channels as they are. Change this on the radio.",
    });
    return;
  }
  if (status === 401 && detail === LOGIN_REQUIRED_DETAIL && !redirecting) {
    // Session ended (expired or signed out elsewhere): go back to the login page.
    redirecting = true;
    // Channel keys are secrets: the link back names the channel by its ref instead.
    const here = hideChannelKeys(
      window.location.pathname + window.location.search + window.location.hash
    );
    window.location.assign(`${LOGIN_PATH}?next=${encodeURIComponent(here)}`);
  }
}

/** Test helper. */
export function resetOthexApiErrorState(): void {
  redirecting = false;
}
