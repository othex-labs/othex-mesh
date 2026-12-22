import type { BotSettings, BotStatus, CommandInfo } from './api';
import type { Tone } from '../ui';

/**
 * Othex bot: what the saved settings would actually do right now.
 *
 * Pure functions (no React), so the page and the tests share them.
 */

export type CheckId =
  | 'server'
  | 'master'
  | 'listen-only'
  | 'paused'
  | 'protected'
  | 'quiet'
  | 'key'
  | 'channels';

export interface CheckItem {
  id: CheckId;
  /** Short name, e.g. "Server". */
  label: string;
  /** True when this check does not stop anything. */
  ok: boolean;
  /** 'all' stops every reply; 'some' stops part of them; 'none' when ok. */
  blocks: 'all' | 'some' | 'none';
  /** One plain sentence. */
  detail: string;
}

export type BotState = 'answering' | 'limited' | 'not-answering';

export interface Checklist {
  state: BotState;
  tone: Tone;
  /** "Off", "Answering", "Answering, with limits". */
  title: string;
  /** One line: the first reason, or what it answers. */
  headline: string;
  items: CheckItem[];
  blocking: CheckItem[];
}

export function clockText(epochSeconds: number, timeZone?: string): string {
  try {
    return new Date(epochSeconds * 1000).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      ...(timeZone ? { timeZone } : {}),
    });
  } catch {
    return new Date(epochSeconds * 1000).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    });
  }
}

/** "in 3 h", "in 25 min", "in 1 d". */
export function inText(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return 'in under a minute';
  if (s < 3600) return `in ${Math.round(s / 60)} min`;
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    const m = Math.round((s % 3600) / 60);
    return m && h < 10 ? `in ${h} h ${m} min` : `in ${h} h`;
  }
  return `in ${Math.round(s / 86400)} d`;
}

/** "Quiet 22:00-07:00, next change in 3 h" (or "Quiet hours off"). */
export function quietSummary(s: BotSettings, st: BotStatus, now?: number): string {
  if (!s.quiet.enabled) return 'Quiet hours off';
  const span = `Quiet ${s.quiet.start}-${s.quiet.end}`;
  const at = st.quiet?.next_change_at;
  const t = now ?? st.now ?? Date.now() / 1000;
  if (!at) return span;
  const when = inText(at - t);
  return st.quiet?.active ? `${span}, quiet now, ends ${when}` : `${span}, starts ${when}`;
}

function enabledChannels(s: BotSettings): string[] {
  return Object.entries(s.channels)
    .filter(([, r]) => r.enabled)
    .map(([k]) => k);
}

/** The effective state of the saved settings, with every reason as a checklist. */
export function botChecklist(s: BotSettings, st: BotStatus, now?: number): Checklist {
  const t = now ?? st.now ?? Date.now() / 1000;
  const items: CheckItem[] = [];
  const add = (item: CheckItem) => items.push(item);

  add(
    st.bots_disabled
      ? {
          id: 'server',
          label: 'Server',
          ok: false,
          blocks: 'all',
          detail:
            st.bots_disabled === 'env'
              ? 'Bots are switched off on the server (MESHCORE_DISABLE_BOTS).'
              : 'Bots are switched off on the server until it restarts.',
        }
      : {
          id: 'server',
          label: 'Server',
          ok: true,
          blocks: 'none',
          detail: 'The server allows bots.',
        }
  );
  add({
    id: 'master',
    label: 'Master switch',
    ok: s.enabled,
    blocks: s.enabled ? 'none' : 'all',
    detail: s.enabled ? 'On.' : 'Off. The bot logs commands but never answers while this is off.',
  });
  add({
    id: 'listen-only',
    label: 'Listen-only',
    ok: !st.read_only,
    blocks: st.read_only ? 'all' : 'none',
    detail: st.read_only
      ? 'The radio is connected listen-only, so nothing can be sent.'
      : 'The radio can send.',
  });

  const paused = st.paused?.active ?? (s.paused && (!s.paused_until || s.paused_until > t));
  const pauseUntil = st.paused?.until ?? s.paused_until;
  add({
    id: 'paused',
    label: 'Paused',
    ok: !paused,
    blocks: paused ? 'all' : 'none',
    detail: !paused
      ? 'Not paused.'
      : pauseUntil
        ? `Muted by an admin till ${clockText(pauseUntil)} (${inText(pauseUntil - t)}). Admin commands still work.`
        : 'Paused by an admin until someone sends !on or taps Resume. Admin commands still work.',
  });

  const chans = enabledChannels(s);
  const offRadio = (st.channels_off_radio ?? []).filter((k) => chans.includes(k));
  const protectedAll =
    offRadio.length > 0 && offRadio.length === chans.length && !s.dm_enabled && !st.own_radios;
  add({
    id: 'protected',
    label: 'Protected radio',
    ok: offRadio.length === 0,
    blocks: offRadio.length === 0 ? 'none' : protectedAll ? 'all' : 'some',
    detail:
      offRadio.length === 0
        ? st.protect_radio
          ? 'The radio is protected; every bot channel is on it.'
          : 'The radio is not protected.'
        : `The radio is protected and ${offRadio.length === 1 ? '1 bot channel is' : `${offRadio.length} bot channels are`} not on it, so the bot stays quiet there. Put the channel on the radio to answer.`,
  });

  const quietNow = Boolean(st.quiet?.active);
  add({
    id: 'quiet',
    label: 'Quiet hours',
    ok: !quietNow,
    blocks: quietNow ? 'all' : 'none',
    detail: quietNow
      ? `Quiet now (${s.quiet.start}-${s.quiet.end}). Only admins get answers, by direct message.`
      : s.quiet.enabled
        ? quietSummary(s, st, t) + '.'
        : 'Quiet hours are off.',
  });

  const askOn = Boolean(s.commands.ask);
  const keyFound = st.key_file.status === 'found';
  add({
    id: 'key',
    label: 'LLM key',
    ok: keyFound || !askOn,
    blocks: !keyFound && askOn ? 'some' : 'none',
    detail: keyFound
      ? 'The LLM key file is found on the server.'
      : askOn
        ? 'No LLM key file on the server, so ask answers with a short fallback. Other commands work.'
        : 'No LLM key file; not needed while ask is off.',
  });

  // A direct message is answered only for someone the access rules let in:
  // anyone (open DMs), the allow-list, or an admin.
  const dmWho = s.dm_enabled && (s.dm_open || s.dm_allow.length > 0 || s.admins.length > 0);
  // The user's own other radios reach the bot by direct message whatever the DM settings say.
  const ownRadios = st.own_radios ?? 0;
  const noWhere = chans.length === 0 && !dmWho && ownRadios === 0;
  add({
    id: 'channels',
    label: 'Where it answers',
    ok: !noWhere,
    blocks: noWhere ? 'all' : 'none',
    detail: noWhere
      ? s.dm_enabled
        ? 'No channel is on, and no one may get a direct message: answering anyone is off and the allow-list and admins are empty.'
        : 'No channel is on and direct messages are off, so there is nowhere to answer.'
      : [
          chans.length === 0
            ? 'No channels'
            : `${chans.length} channel${chans.length === 1 ? '' : 's'}`,
          !s.dm_enabled
            ? 'no direct messages'
            : dmWho
              ? 'direct messages'
              : 'no one allowed by direct message',
        ].join(' and ') +
        (ownRadios > 0 && !dmWho ? '. Direct messages from your own radios are answered.' : '.'),
  });

  const blocking = items.filter((i) => !i.ok);
  const all = blocking.filter((i) => i.blocks === 'all');
  let state: BotState;
  if (all.length) state = 'not-answering';
  else if (blocking.length) state = 'limited';
  else state = 'answering';
  const tone: Tone = state === 'answering' ? 'ok' : state === 'limited' ? 'warn' : 'off';
  const title =
    state === 'answering' ? 'Answering' : state === 'limited' ? 'Answering, with limits' : 'Off';
  const headline =
    state === 'answering' ? 'The bot answers allowed commands.' : (all[0] ?? blocking[0]).detail;
  return { state, tone, title, headline, items, blocking };
}

/**
 * How many commands are on: every registry entry whose switch (its group's,
 * for the games) is on. Without the registry yet, the switches that are on.
 */
export function commandsOn(s: BotSettings, registry: CommandInfo[] = []): number {
  if (!registry.length) return Object.values(s.commands).filter(Boolean).length;
  return registry.filter((c) => s.commands[c.group ?? c.name]).length;
}

/** One line about the saved settings (separate from what happens right now). */
export function savedSummary(s: BotSettings, registry: CommandInfo[] = []): string {
  const chans = enabledChannels(s).length;
  const cmds = commandsOn(s, registry);
  return [
    `master ${s.enabled ? 'on' : 'off'}`,
    `${chans} channel${chans === 1 ? '' : 's'}`,
    `DM ${s.dm_enabled ? (s.dm_open ? 'anyone' : 'allow-list') : 'off'}`,
    `${cmds} command${cmds === 1 ? '' : 's'} on`,
  ].join(' · ');
}

// ------------------------------------------------------------------ drafts

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

export function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => deepEqual(v, b[i]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    return ka.length === kb.length && ka.every((k) => deepEqual(a[k], b[k]));
  }
  return false;
}

/**
 * Carry unsaved edits onto newly saved settings: a field the user did not
 * touch (draft equals the old saved value) takes the new saved value; an
 * edited field keeps the user's value. Objects are compared field by field.
 */
export function rebaseDraft<T>(oldSaved: T, newSaved: T, draft: T): T {
  if (deepEqual(draft, oldSaved)) return newSaved;
  if (isPlainObject(oldSaved) && isPlainObject(newSaved) && isPlainObject(draft)) {
    const out: Record<string, unknown> = {};
    const keys = new Set([...Object.keys(newSaved), ...Object.keys(draft)]);
    for (const k of keys) {
      if (!(k in draft)) {
        if (!(k in oldSaved)) out[k] = newSaved[k];
        continue;
      }
      if (!(k in newSaved) && deepEqual(draft[k], oldSaved[k])) continue;
      out[k] = rebaseDraft(oldSaved[k], newSaved[k], draft[k]);
    }
    return out as T;
  }
  return draft;
}

/** Unsaved edits plus, per field, the saved value they were made on. */
export interface Edit<T> {
  draft: T;
  /** Raw saved values under the draft's edits (equal to the saved value where nothing is edited). */
  base: T;
}

/**
 * Carry unsaved edits onto newly saved settings, keeping for each edited field
 * the saved value it was made on (its base). A field that is not edited (the
 * draft equals the old or the new saved value) takes the new saved value and
 * base. An edited field keeps the user's value and its old base, so saving it
 * over a change made elsewhere shows a conflict instead of overwriting it.
 *
 * `oldSaved` and `newSaved` are what the form shows (time zone filled in);
 * `newRaw` is what the server holds, used for the base.
 */
export function rebaseEdit<T>(oldSaved: T, newSaved: T, draft: T, base: T, newRaw: T): Edit<T> {
  if (deepEqual(draft, oldSaved) || deepEqual(draft, newSaved)) {
    return { draft: newSaved, base: newRaw };
  }
  if (isPlainObject(oldSaved) && isPlainObject(newSaved) && isPlainObject(draft)) {
    const b: Record<string, unknown> = isPlainObject(base) ? base : {};
    const raw: Record<string, unknown> = isPlainObject(newRaw) ? newRaw : {};
    const outD: Record<string, unknown> = {};
    const outB: Record<string, unknown> = {};
    const keys = new Set([...Object.keys(newSaved), ...Object.keys(draft)]);
    for (const k of keys) {
      if (!(k in draft)) {
        // Removed here: stays removed; added elsewhere: taken.
        if (!(k in oldSaved)) {
          outD[k] = newSaved[k];
          if (k in raw) outB[k] = raw[k];
        } else if (k in b) {
          outB[k] = b[k];
        }
        continue;
      }
      if (!(k in newSaved)) {
        // Removed elsewhere. Untouched here: gone. Edited here: kept with its
        // old base, so a save shows the clash instead of bringing it back.
        if (deepEqual(draft[k], oldSaved[k])) continue;
        outD[k] = draft[k];
        if (k in b) outB[k] = b[k];
        continue;
      }
      const r = rebaseEdit(oldSaved[k], newSaved[k], draft[k], b[k], raw[k]);
      outD[k] = r.draft;
      if (r.base !== undefined) outB[k] = r.base;
    }
    return { draft: outD as T, base: outB as T };
  }
  return { draft, base };
}

/** Set (or with `value` undefined, remove) one "head" or "head.sub" path. */
export function withPath<T extends object>(obj: T, path: string, value: unknown): T {
  const [head, ...rest] = path.split('.');
  const sub = rest.join('.');
  const o = obj as Record<string, unknown>;
  if (!sub) {
    const out = { ...o };
    if (value === undefined) delete out[head];
    else out[head] = value;
    return out as T;
  }
  const inner = isPlainObject(o[head]) ? { ...(o[head] as Record<string, unknown>) } : {};
  if (value === undefined) delete inner[sub];
  else inner[sub] = value;
  return { ...o, [head]: inner } as T;
}

/** Read one "head" or "head.sub" path (undefined when missing). */
export function atPath(obj: object, path: string): unknown {
  const [head, ...rest] = path.split('.');
  const sub = rest.join('.');
  const v = (obj as Record<string, unknown>)[head];
  if (!sub) return v;
  return isPlainObject(v) ? v[sub] : undefined;
}

/** True when any of `keys` differs between the draft and the saved settings. */
export function keysDirty<T extends object>(
  saved: T,
  draft: T,
  keys: readonly (keyof T)[]
): boolean {
  return keys.some((k) => !deepEqual(saved[k], draft[k]));
}

/**
 * Readable name for a settings path from a conflict ("limits.global_seconds").
 * A channel path holds the channel's key, which is a secret for a private
 * channel: it is shown by name (from `channelName`), never as the key.
 */
export function pathLabel(path: string, channelName?: (key: string) => string | null): string {
  const [head, ...rest] = path.split('.');
  const sub = rest.join('.');
  if (head === 'channels' && sub) {
    return `Channel: ${channelName?.(sub.toUpperCase()) || 'a channel without a name'}`;
  }
  const heads: Record<string, string> = {
    enabled: 'Master switch',
    dm_enabled: 'Direct messages',
    dm_open: 'Answer anyone by DM',
    commands: 'Command',
    channels: 'Channel',
    dm_allow: 'Allowed senders',
    admins: 'Admins',
    ban_keys: 'Banned keys',
    ban_names: 'Banned names',
    name_allow_enabled: 'Name allow-list',
    name_allow: 'Allowed names',
    limits: 'Limit',
    quiet: 'Quiet hours',
    timezone: 'Time zone',
    llm: 'LLM',
    weather_units: 'Weather units',
    onboarding: 'Intro',
    paused: 'Paused',
    paused_until: 'Muted until',
    max_age_seconds: 'Max message age',
  };
  const name = heads[head] ?? head;
  return sub ? `${name}: ${sub.replace(/_/g, ' ')}` : name;
}

export function valueText(v: unknown): string {
  if (v === null || v === undefined) return 'not set';
  if (typeof v === 'boolean') return v ? 'on' : 'off';
  if (Array.isArray(v)) return v.length ? v.join(', ') : 'empty';
  if (isPlainObject(v)) {
    if ('enabled' in v && 'limit_seconds' in v) {
      const r = v as { enabled: boolean; limit_seconds: number | null };
      return `${r.enabled ? 'on' : 'off'}${r.limit_seconds !== null ? `, gap ${r.limit_seconds} s` : ''}`;
    }
    return JSON.stringify(v);
  }
  return String(v);
}

/** The browser's time zone (used to prefill an empty bot time zone). */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
}

// ------------------------------------------------------------------ channel ids

const K256 = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

/** SHA-256 of `data`, as hex (small and synchronous; used for channel ids only). */
export function sha256Hex(data: Uint8Array): string {
  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const bitLen = data.length * 8;
  const total = Math.ceil((data.length + 9) / 64) * 64;
  const buf = new Uint8Array(total);
  buf.set(data);
  buf[data.length] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(total - 8, Math.floor(bitLen / 2 ** 32));
  view.setUint32(total - 4, bitLen >>> 0);
  const w = new Uint32Array(64);
  const rotr = (x: number, n: number) => (x >>> n) | (x << (32 - n));
  for (let off = 0; off < total; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(off + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) {
      const t1 =
        (hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i]) >>>
        0;
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      hh = g;
      g = f;
      f = e;
      e = (d + t1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (t1 + t2) >>> 0;
    }
    h[0] += a;
    h[1] += b;
    h[2] += c;
    h[3] += d;
    h[4] += e;
    h[5] += f;
    h[6] += g;
    h[7] += hh;
  }
  return [...h].map((x) => x.toString(16).padStart(8, '0')).join('');
}

/**
 * Short, non-reversible id of a channel key (first 8 hex of its SHA-256), the
 * same id the server's activity log uses. Shown instead of the key, which is
 * a private channel's secret.
 */
export function channelId(key: string): string {
  const raw = key.trim();
  let bytes: Uint8Array;
  if (raw.length % 2 === 0 && /^[0-9a-fA-F]*$/.test(raw)) {
    bytes = new Uint8Array(raw.length / 2);
    for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(raw.slice(i * 2, i * 2 + 2), 16);
  } else {
    bytes = new TextEncoder().encode(raw.toUpperCase());
  }
  return sha256Hex(bytes).slice(0, 8);
}

/** UTF-8 length of a text (radio slot names are limited in bytes, not letters). */
export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}
