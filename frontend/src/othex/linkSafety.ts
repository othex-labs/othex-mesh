/**
 * Othex: decide what in a message becomes a clickable link.
 *
 * Only plain http/https URLs with an ASCII host turn into links. Everything
 * else (javascript:, data:, vbscript:, file:, lookalike unicode hosts, URLs
 * with user:pass@) stays plain text. Trailing sentence punctuation and an
 * unbalanced closing bracket are left outside the link.
 */

// Candidates: an http(s) scheme in any case, then non-space characters.
const CANDIDATE = /\bhttps?:\/\/[^\s<>"'`]+/gi;

const TRAILING = /[.,;:!?'"*_~]+$/;

function trimCandidate(raw: string): string {
  let s = raw;
  for (;;) {
    const before = s;
    s = s.replace(TRAILING, '');
    for (const [open, close] of [
      ['(', ')'],
      ['[', ']'],
      ['{', '}'],
    ]) {
      if (s.endsWith(close)) {
        const opens = s.split(open).length - 1;
        const closes = s.split(close).length - 1;
        if (closes > opens) s = s.slice(0, -1);
      }
    }
    if (s === before) return s;
  }
}

/**
 * Returns the normalized href when `candidate` is a safe http(s) URL, else null.
 */
// eslint-disable-next-line no-control-regex
const INVISIBLE = /[\u0000-\u0020\u007f-\u00a0\u00ad\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]/;

export function safeHref(candidate: string): string | null {
  const text = candidate.trim();
  // Scheme must be literally http or https, typed in ASCII, right at the start.
  if (!/^https?:\/\//i.test(text)) return null;
  // Control characters, spaces and invisible/bidi characters never appear in a real link.
  if (INVISIBLE.test(text)) return null;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
  if (url.username || url.password) return null;
  // Host as typed must be ASCII: blocks lookalike letters (Cyrillic a, fullwidth
  // dots) that the URL parser would quietly turn into punycode.
  const typedHost = text.replace(/^https?:\/\//i, '').split(/[/?#]/, 1)[0];
  if (!/^[\x21-\x7e]+$/.test(typedHost)) return null;
  if (url.hostname.startsWith('xn--') || url.hostname.includes('.xn--')) return null;
  if (!url.hostname || !/^[a-z0-9.\-[\]:]+$/i.test(url.hostname)) return null;
  return url.href;
}

import { findMeshpicLinks, meshpicPageUrl } from './meshpic/links';

export type LinkPart =
  | { type: 'text'; text: string }
  | { type: 'link'; text: string; href: string };

/** Split text into plain parts and safe links, in order. */
export function splitSafeLinks(text: string): LinkPart[] {
  const parts: LinkPart[] = [];
  let last = 0;
  CANDIDATE.lastIndex = 0;
  for (let m = CANDIDATE.exec(text); m; m = CANDIDATE.exec(text)) {
    const start = m.index;
    // Must not be glued to a word or a scheme like "xhttps://" or "javascript:https://".
    const prev = start > 0 ? text[start - 1] : '';
    if (prev && /[\p{L}\p{N}_:/@.-]/u.test(prev)) continue;
    const trimmed = trimCandidate(m[0]);
    const href = safeHref(trimmed);
    if (!href) continue;
    if (start > last) parts.push({ type: 'text', text: text.slice(last, start) });
    parts.push({ type: 'link', text: trimmed, href });
    last = start + trimmed.length;
    CANDIDATE.lastIndex = last;
  }
  if (last < text.length) parts.push({ type: 'text', text: text.slice(last) });
  return parts.flatMap(withBareMeshpicLinks);
}

/**
 * A bare "meshpic.org/abc" (typed without https://, as most radios send it) also
 * becomes a link, always to the fixed https://meshpic.org page for that id.
 */
function withBareMeshpicLinks(part: LinkPart): LinkPart[] {
  if (part.type !== 'text') return [part];
  const found = findMeshpicLinks(part.text);
  if (found.length === 0) return [part];
  const out: LinkPart[] = [];
  let last = 0;
  for (const f of found) {
    if (f.start > last) out.push({ type: 'text', text: part.text.slice(last, f.start) });
    out.push({ type: 'link', text: f.text, href: meshpicPageUrl(f.id) });
    last = f.start + f.text.length;
  }
  if (last < part.text.length) out.push({ type: 'text', text: part.text.slice(last) });
  return out;
}

export const SAFE_LINK_PROPS = { target: '_blank', rel: 'noopener noreferrer' } as const;
