/** Othex: plain-words helpers for the Radio controls page (no React, easy to test). */

import type { AppSettings, AppSettingsUpdate, RadioConfig, RadioConfigUpdate } from '../../types';
import { RADIO_PRESETS } from '../../utils/radioPresets';
import type {
  AutoAddSave,
  AutoAddSettings,
  AutoAddTypes,
  ConnectionState,
  SchedulerCaps,
} from './radioApi';

// ------------------------------------------------------------------ battery

/** Single-cell LiPo resting voltage (mV) to charge (%), a rough but familiar curve. */
const LIPO_CURVE: [number, number][] = [
  [4200, 100],
  [4150, 95],
  [4110, 90],
  [4080, 85],
  [4020, 80],
  [3980, 75],
  [3950, 70],
  [3910, 65],
  [3870, 60],
  [3850, 55],
  [3840, 50],
  [3820, 45],
  [3800, 40],
  [3790, 35],
  [3770, 30],
  [3750, 25],
  [3730, 20],
  [3710, 15],
  [3690, 10],
  [3610, 5],
  [3270, 0],
];

/** Estimated charge in percent, or null when there is no reading. */
export function batteryPercent(mv: number | null | undefined): number | null {
  if (mv == null || !Number.isFinite(mv) || mv <= 0) return null;
  if (mv >= LIPO_CURVE[0][0]) return 100;
  const last = LIPO_CURVE[LIPO_CURVE.length - 1];
  if (mv <= last[0]) return 0;
  for (let i = 1; i < LIPO_CURVE.length; i++) {
    const [v1, p1] = LIPO_CURVE[i];
    const [v0, p0] = LIPO_CURVE[i - 1];
    if (mv >= v1) return Math.round(p1 + ((mv - v1) / (v0 - v1)) * (p0 - p1));
  }
  return 0;
}

/** "78% · 4.01 V", or "Not read yet". */
export function batteryText(mv: number | null | undefined): string {
  const pct = batteryPercent(mv);
  if (pct == null || mv == null) return 'Not read yet';
  return `${pct}% · ${(mv / 1000).toFixed(2)} V`;
}

// ------------------------------------------------------------------ time words

/** "just now", "9 min ago", "5 h ago", "3 d ago"; "never" for none. */
export function ago(ts: number | null | undefined, now = Date.now() / 1000): string {
  if (!ts) return 'never';
  const s = Math.max(0, Math.round(now - ts));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/** "in 12 s", "in 4 min", "in 2 h". */
export function inTime(ts: number | null | undefined, now = Date.now() / 1000): string {
  if (!ts) return 'not planned';
  const s = Math.max(0, Math.round(ts - now));
  if (s < 5) return 'now';
  if (s < 60) return `in ${s} s`;
  if (s < 3600) return `in ${Math.ceil(s / 60)} min`;
  return `in ${Math.round(s / 3600)} h`;
}

/** "29:41" for a countdown (minutes:seconds; hours roll into minutes). */
export function countdown(until: number | null | undefined, now = Date.now() / 1000): string {
  if (!until) return '';
  const s = Math.max(0, Math.round(until - now));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** Uptime like "3 d 4 h", "2 h 10 min", "12 min". */
export function uptimeText(secs: number | null | undefined): string {
  if (secs == null) return 'Not read yet';
  const d = Math.floor(secs / 86400);
  const h = Math.floor((secs % 86400) / 3600);
  const m = Math.floor((secs % 3600) / 60);
  if (d) return `${d} d ${h} h`;
  if (h) return `${h} h ${m} min`;
  return `${m} min`;
}

/** Clock drift, read only: "In step", "4 s behind", "2 min ahead". */
export function driftText(drift: number | null | undefined): string {
  if (drift == null) return 'Not read yet';
  const a = Math.abs(drift);
  if (a < 3) return 'In step';
  const amount =
    a < 120
      ? `${Math.round(a)} s`
      : a < 7200
        ? `${Math.round(a / 60)} min`
        : `${Math.round(a / 3600)} h`;
  return `${amount} ${drift > 0 ? 'ahead' : 'behind'}`;
}

// ------------------------------------------------------------------ radio parameters

/** The named preset these values match, or null. */
export function presetName(freq: number, bw: number, sf: number, cr: number): string | null {
  const p = RADIO_PRESETS.find((x) => x.freq === freq && x.bw === bw && x.sf === sf && x.cr === cr);
  return p ? p.name : null;
}

/** "910.525 MHz · USA/Canada" or "910.525 MHz · BW 62.5 SF 7 CR 5". */
export function frequencyText(radio: RadioConfig['radio'] | null | undefined): string {
  if (!radio) return 'Not read yet';
  const preset = presetName(radio.freq, radio.bw, radio.sf, radio.cr);
  return `${radio.freq} MHz · ${preset ?? `BW ${radio.bw} SF ${radio.sf} CR ${radio.cr}`}`;
}

/** TX power chips up to the radio's maximum (the maximum itself is always offered). */
export function txPowerChips(max: number | null | undefined): number[] {
  const cap = typeof max === 'number' && max > 0 ? max : 22;
  const chips = [2, 10, 14, 17, 20, 22, 27, 30].filter((p) => p < cap);
  return [...chips.slice(-4), cap];
}

/** Problem with a TX power entry in plain words, or null. */
export function txPowerError(value: string, max: number | null | undefined): string | null {
  const n = Number(value);
  if (value.trim() === '' || !Number.isInteger(n)) return 'Enter whole dBm.';
  if (n < -9) return 'That is below what radios accept.';
  if (typeof max === 'number' && max > 0 && n > max) return `This radio allows up to ${max} dBm.`;
  return null;
}

export const PRIVATE_KEY_HEX_LEN = 128;

/** Helper line for the private-key field; ready when exactly 128 hex characters are typed. */
export function privateKeyHelp(value: string): { ready: boolean; text: string } {
  const v = value.trim();
  if (!v)
    return { ready: false, text: `Paste the ${PRIVATE_KEY_HEX_LEN}-character hex key (64 bytes).` };
  if (/[^0-9a-fA-F]/.test(v)) return { ready: false, text: 'Only 0-9 and a-f are allowed.' };
  if (v.length !== PRIVATE_KEY_HEX_LEN)
    return { ready: false, text: `${v.length} of ${PRIVATE_KEY_HEX_LEN} characters.` };
  return { ready: true, text: 'Looks complete. Setting it changes who this radio is on the mesh.' };
}

// ------------------------------------------------------------------ diffs for confirms

const TELEMETRY_MODE = ['Deny', 'Per contact', 'Allow all'];
const PATH_HASH = ['1 byte', '2 bytes', '3 bytes'];

function show(v: unknown): string {
  if (v === undefined || v === null || v === '') return '(none)';
  if (typeof v === 'boolean') return v ? 'on' : 'off';
  return String(v);
}

function line(label: string, before: unknown, after: unknown, unit = ''): string {
  const u = unit ? ` ${unit}` : '';
  if (before === undefined) return `${label}: ${show(after)}${u}`;
  return `${label} ${show(before)} → ${show(after)}${u}`;
}

/**
 * The confirm text for a radio settings write: one line per changed value,
 * "TX power 17 → 22 dBm". Values equal to the current ones are left out.
 * Without the current config every sent value is listed as "label: value".
 */
export function describeConfigDiff(
  update: RadioConfigUpdate,
  current?: RadioConfig | null
): string {
  const lines: string[] = [];
  const add = (label: string, b: unknown, a: unknown, unit = '') => {
    if (a === undefined) return;
    if (current && b === a) return;
    lines.push(line(label, current ? b : undefined, a, unit));
  };
  add('Name', current?.name, update.name);
  add('Latitude', current?.lat, update.lat);
  add('Longitude', current?.lon, update.lon);
  add('TX power', current?.tx_power, update.tx_power, 'dBm');
  if (update.radio) {
    const r0 = current?.radio;
    add('Frequency', r0?.freq, update.radio.freq, 'MHz');
    add('Bandwidth', r0?.bw, update.radio.bw, 'kHz');
    add('Spreading factor', r0?.sf, update.radio.sf);
    add('Coding rate', r0?.cr, update.radio.cr);
  }
  const ph = (v: number | undefined) => (v === undefined ? undefined : (PATH_HASH[v] ?? String(v)));
  add('Path hash', ph(current?.path_hash_mode), ph(update.path_hash_mode));
  const loc = (v: string | undefined) =>
    v === undefined ? undefined : v === 'current' ? 'included' : 'left out';
  add(
    'Location in adverts',
    loc(current ? (current.advert_location_source ?? 'current') : undefined),
    loc(update.advert_location_source)
  );
  add(
    'Extra direct ACK',
    current ? (current.multi_acks_enabled ?? false) : undefined,
    update.multi_acks_enabled
  );
  const tm = (v: number | undefined) =>
    v === undefined ? undefined : (TELEMETRY_MODE[v] ?? String(v));
  add(
    'Share battery',
    tm(current ? (current.telemetry_mode_base ?? 0) : undefined),
    tm(update.telemetry_mode_base)
  );
  add(
    'Share location',
    tm(current ? (current.telemetry_mode_loc ?? 0) : undefined),
    tm(update.telemetry_mode_loc)
  );
  add(
    'Share sensors',
    tm(current ? (current.telemetry_mode_env ?? 0) : undefined),
    tm(update.telemetry_mode_env)
  );
  return lines.length ? lines.join('\n') : 'No changes.';
}

/** Only the values that differ from the current config (so a Save writes just those). */
export function changedOnly(update: RadioConfigUpdate, current: RadioConfig): RadioConfigUpdate {
  const out: RadioConfigUpdate = {};
  if (update.name !== undefined && update.name !== current.name) out.name = update.name;
  // Each coordinate on its own, so saving one never writes back a stale other one.
  if (update.lat !== undefined && update.lat !== current.lat) out.lat = update.lat;
  if (update.lon !== undefined && update.lon !== current.lon) out.lon = update.lon;
  if (update.tx_power !== undefined && update.tx_power !== current.tx_power)
    out.tx_power = update.tx_power;
  if (update.radio) {
    const a = update.radio;
    const b = current.radio;
    if (a.freq !== b.freq || a.bw !== b.bw || a.sf !== b.sf || a.cr !== b.cr) out.radio = a;
  }
  if (update.path_hash_mode !== undefined && update.path_hash_mode !== current.path_hash_mode)
    out.path_hash_mode = update.path_hash_mode;
  if (
    update.advert_location_source !== undefined &&
    update.advert_location_source !== (current.advert_location_source ?? 'current')
  )
    out.advert_location_source = update.advert_location_source;
  if (
    update.multi_acks_enabled !== undefined &&
    update.multi_acks_enabled !== (current.multi_acks_enabled ?? false)
  )
    out.multi_acks_enabled = update.multi_acks_enabled;
  for (const k of ['telemetry_mode_base', 'telemetry_mode_loc', 'telemetry_mode_env'] as const) {
    if (update[k] !== undefined && update[k] !== (current[k] ?? 0)) out[k] = update[k];
  }
  return out;
}

function hours(secs: number | undefined): string | undefined {
  if (secs === undefined) return undefined;
  if (!secs) return 'off';
  const h = Math.round(secs / 3600);
  return `every ${h} h`;
}

/** The confirm text for app-side settings, as a diff when the current values are known. */
export function describeAppSettingsDiff(
  update: AppSettingsUpdate,
  current?: AppSettings | null
): string {
  const lines: string[] = [];
  if (update.flood_scope !== undefined)
    lines.push(
      line(
        'Flood scope',
        current ? current.flood_scope || '(none, plain flood)' : undefined,
        update.flood_scope || '(none, plain flood)'
      )
    );
  if (update.advert_interval !== undefined)
    lines.push(
      line('Advert interval', hours(current?.advert_interval), hours(update.advert_interval))
    );
  if (update.max_radio_contacts !== undefined)
    lines.push(
      line('Max contacts on radio', current?.max_radio_contacts, update.max_radio_contacts)
    );
  if (update.known_regions !== undefined) {
    const before = new Set(current?.known_regions ?? []);
    const after = new Set(update.known_regions);
    const added = [...after].filter((r) => !before.has(r));
    const removed = [...before].filter((r) => !after.has(r));
    if (added.length) lines.push(`Known regions added: ${added.join(', ')}`);
    if (removed.length) lines.push(`Known regions removed: ${removed.join(', ')}`);
  }
  if (update.auto_resend_channel !== undefined)
    lines.push(
      line(
        'Auto-resend unheard channel messages',
        current?.auto_resend_channel,
        update.auto_resend_channel
      )
    );
  return lines.length ? lines.join('\n') : 'No changes.';
}

/** Advert interval confirm: never promises scheduled adverts the server will not send. */
export function advertIntervalSends(scheduler: SchedulerCaps | null | undefined): string {
  if (scheduler?.periodic_advert)
    return 'The server sends a flood advert from this radio on this schedule.';
  if (scheduler)
    return 'This only saves the interval. This server does not send scheduled adverts while the radio is protected or listen only, so nothing goes on air on this schedule.';
  return 'This saves the interval. The server sends scheduled adverts only while it runs the radio in full mode (not protected or listen only).';
}

/** Advert confirm: mentions the location only when adverts carry one. */
export function advertSends(
  mode: 'flood' | 'zero_hop',
  radioName: string,
  config: Pick<RadioConfig, 'advert_location_source' | 'lat' | 'lon'> | null | undefined
): string {
  const how =
    mode === 'flood'
      ? 'a flood advert (every repeater in range passes it on)'
      : 'a zero-hop advert (only radios that hear this one directly)';
  const withLocation = (config?.advert_location_source ?? 'current') === 'current';
  if (!withLocation)
    return `This sends ${how} with the name of ${radioName}. No location is included.`;
  const hasFix = config && (config.lat !== 0 || config.lon !== 0);
  return hasFix
    ? `This sends ${how} with the name of ${radioName} and its location (${config.lat.toFixed(4)}, ${config.lon.toFixed(4)}).`
    : `This sends ${how} with the name of ${radioName} and the location the radio holds.`;
}

// ------------------------------------------------------------------ connection

/** One plain line for the Connection section and the summary card. */
export function linkLine(
  state: string | undefined,
  conn: ConnectionState | null | undefined,
  now = Date.now() / 1000
): string {
  if (state === 'connected') return 'Link up';
  if (state === 'initializing') return 'Starting up';
  if (conn?.paused || state === 'paused') {
    return conn?.pause_until
      ? `Paused · resumes ${inTime(conn.pause_until, now)}`
      : 'Paused until you resume';
  }
  if (state === 'connecting') return 'Trying to connect';
  return 'Not connected';
}

/** "Tried 12 s ago · next try in 4 s" for a link that is down. */
export function retryLine(
  conn: ConnectionState | null | undefined,
  now = Date.now() / 1000
): string | null {
  if (!conn || conn.connected || conn.paused) return null;
  const parts: string[] = [];
  if (conn.last_attempt_at) parts.push(`Tried ${ago(conn.last_attempt_at, now)}`);
  if (conn.next_attempt_at) parts.push(`next try ${inTime(conn.next_attempt_at, now)}`);
  return parts.length ? parts.join(' · ') : null;
}

/**
 * Pure: a radio or server error in plain words. Drops raw firmware dicts
 * ("{'error_code': 1, ...}") and core hints that do not fit Othex's
 * stop-on-failure flow.
 */
export function plainRadioError(raw: string): string {
  const unsupported = /UNSUPPORTED_CMD/.test(raw);
  const base = raw
    .replace(/\s*You're free to attempt interaction;[^.]*\./g, '')
    .replace(/\s*\(?\{[^}]*\}\)?/g, '')
    .replace(/[\s:.]+$/, '')
    .trim();
  if (unsupported) return `${base || 'Not sent'}: this radio does not support that command.`;
  if (!base || base === raw.trim()) return raw;
  return `${base}.`;
}

// ------------------------------------------------------------------ auto-add

/** What the Auto-add contacts group edits. */
export interface AutoAddDraft {
  every: boolean | null;
  types: AutoAddTypes;
  overwrite: boolean;
  maxHops: number | null;
}

export const AUTOADD_TYPE_NAMES: Record<keyof AutoAddTypes, string> = {
  chat: 'Companions',
  repeater: 'Repeaters',
  room: 'Room servers',
  sensor: 'Sensors',
};

const AUTOADD_TYPE_KEYS = Object.keys(AUTOADD_TYPE_NAMES) as (keyof AutoAddTypes)[];

export function autoAddDraft(s: AutoAddSettings): AutoAddDraft {
  return {
    every: s.adds_every_type,
    types: { ...s.types },
    overwrite: s.overwrite_oldest,
    maxHops: s.max_hops,
  };
}

/** The radio's distance limit in words: 0 any, 1 direct only, N up to N-1 hops. */
export function maxHopsLabel(n: number): string {
  if (n <= 0) return 'Any distance';
  if (n === 1) return 'Direct only';
  return `Up to ${n - 1} hop${n === 2 ? '' : 's'}`;
}

/**
 * 1.2.0: the chip under "Maximum hops": Any, Direct, 1 hop, 2 hops... The radio
 * stores n for up to n-1 hops, so 2 is "1 hop".
 */
export function maxHopsShort(n: number): string {
  if (n <= 0) return 'Any';
  if (n === 1) return 'Direct';
  return `${n - 1} hop${n === 2 ? '' : 's'}`;
}

const HOP_CHOICES = [0, 1, 2, 3, 4, 6, 9];

/** The distance chips, with the radio's own value added when it is not a usual one. */
export function maxHopsChips(current: number | null): { value: number; label: string }[] {
  const values = [...HOP_CHOICES];
  if (current !== null && !values.includes(current)) values.push(current);
  return values.sort((a, b) => a - b).map((value) => ({ value, label: maxHopsShort(value) }));
}

/** Only what the draft changes, as the save request sends it. */
export function autoAddChanges(
  s: AutoAddSettings,
  d: AutoAddDraft
): Omit<AutoAddSave, 'device' | 'seen'> {
  const out: Omit<AutoAddSave, 'device' | 'seen'> = {};
  if (d.every !== null && d.every !== s.adds_every_type) out.adds_every_type = d.every;
  const types: Partial<AutoAddTypes> = {};
  for (const k of AUTOADD_TYPE_KEYS) if (d.types[k] !== s.types[k]) types[k] = d.types[k];
  if (Object.keys(types).length > 0) out.types = types;
  if (d.overwrite !== s.overwrite_oldest) out.overwrite_oldest = d.overwrite;
  if (d.maxHops !== null && d.maxHops !== s.max_hops) out.max_hops = d.maxHops;
  return out;
}

/** The confirm text: one line per changed setting, "Repeaters off → on". */
export function describeAutoAddDiff(s: AutoAddSettings, d: AutoAddDraft): string {
  const c = autoAddChanges(s, d);
  const lines: string[] = [];
  if (c.adds_every_type !== undefined)
    lines.push(line('Add every type', s.adds_every_type ?? undefined, c.adds_every_type));
  for (const k of AUTOADD_TYPE_KEYS)
    if (c.types?.[k] !== undefined) lines.push(line(AUTOADD_TYPE_NAMES[k], s.types[k], c.types[k]));
  if (c.overwrite_oldest !== undefined)
    lines.push(line('Overwrite oldest when full', s.overwrite_oldest, c.overwrite_oldest));
  if (c.max_hops !== undefined)
    lines.push(
      line(
        'Maximum hops',
        s.max_hops === null ? undefined : maxHopsShort(s.max_hops),
        maxHopsShort(c.max_hops)
      )
    );
  return lines.join('\n');
}

/** One line for the closed section. */
export function autoAddSummary(s: AutoAddSettings | null): string {
  if (!s) return 'What the radio does with nodes it hears for the first time';
  const what =
    s.adds_every_type === true
      ? 'Every type'
      : AUTOADD_TYPE_KEYS.filter((k) => s.types[k])
          .map((k) => AUTOADD_TYPE_NAMES[k].toLowerCase())
          .join(', ') || 'No types';
  const words = what.charAt(0).toUpperCase() + what.slice(1);
  return `${words} · ${s.overwrite_oldest ? 'overwrites oldest when full' : 'stops when full'}${
    s.max_hops ? ` · ${maxHopsLabel(s.max_hops).toLowerCase()}` : ''
  }`;
}
