import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { AppSettings, AppSettingsUpdate, RadioConfig, RadioConfigUpdate } from '../../types';
import { changedOnly, txPowerError } from './radioFacts';

/**
 * Othex: the Radio controls form, held by the page. Sections unmount while
 * closed, so their values live here and survive opening another section.
 * Each group builds only its own changes (one Save per group).
 */
export interface RadioForm {
  name: string;
  lat: string;
  lon: string;
  txPower: string;
  freq: string;
  bw: string;
  sf: string;
  cr: string;
  pathHashMode: string;
  advertLocation: 'off' | 'current';
  multiAcks: boolean;
  telBase: number;
  telLoc: number;
  telEnv: number;
  floodScope: string;
  knownRegions: string[];
  maxContacts: string;
  advertHours: string;
  autoResend: boolean;
}

export type RadioGroup = 'identity' | 'params' | 'location' | 'telemetry' | 'messaging';

function stripScope(scope: string | undefined): string {
  const s = scope ?? '';
  return s.startsWith('#') ? s.slice(1) : s;
}

export function formFrom(config: RadioConfig, app: AppSettings | null): RadioForm {
  return {
    name: config.name,
    lat: String(config.lat),
    lon: String(config.lon),
    txPower: String(config.tx_power),
    freq: String(config.radio.freq),
    bw: String(config.radio.bw),
    sf: String(config.radio.sf),
    cr: String(config.radio.cr),
    pathHashMode: String(config.path_hash_mode ?? 0),
    advertLocation: config.advert_location_source ?? 'current',
    multiAcks: config.multi_acks_enabled ?? false,
    telBase: config.telemetry_mode_base ?? 0,
    telLoc: config.telemetry_mode_loc ?? 0,
    telEnv: config.telemetry_mode_env ?? 0,
    ...appPart(app),
  };
}

type AppPart = Pick<
  RadioForm,
  'floodScope' | 'knownRegions' | 'maxContacts' | 'advertHours' | 'autoResend'
>;

function appPart(app: AppSettings | null): AppPart {
  return {
    floodScope: stripScope(app?.flood_scope),
    knownRegions: [...(app?.known_regions ?? [])],
    maxContacts: String(app?.max_radio_contacts ?? ''),
    advertHours: String(Math.round((app?.advert_interval ?? 0) / 3600)),
    autoResend: app?.auto_resend_channel ?? false,
  };
}

/** The radio keeps MHz and kHz as a whole number of thousandths, at least one. */
function fitsRadioUnits(v: number): boolean {
  return v >= 0.001 && Number(v.toFixed(3)) === v;
}
const RADIO_UNITS_ERROR = 'Frequency and bandwidth go from 0.001 up, with at most three decimals.';

const num = (v: string) => (v.trim() === '' ? NaN : Number(v));

/** The radio-config part of one group, only values that differ; null with a plain error. */
export function radioUpdateFor(
  group: RadioGroup,
  f: RadioForm,
  config: RadioConfig
): { update: RadioConfigUpdate; error: string | null } {
  let update: RadioConfigUpdate = {};
  if (group === 'identity') {
    if (!f.name.trim()) return { update, error: 'The radio needs a name.' };
    update = { name: f.name.trim() };
  } else if (group === 'params') {
    const txErr = txPowerError(f.txPower, config.max_tx_power);
    if (txErr) return { update, error: txErr };
    const radio = { freq: num(f.freq), bw: num(f.bw), sf: num(f.sf), cr: num(f.cr) };
    if (Object.values(radio).some((v) => Number.isNaN(v)))
      return {
        update,
        error: 'Frequency, bandwidth, spreading factor and coding rate need numbers.',
      };
    if (![radio.freq, radio.bw].every(fitsRadioUnits)) return { update, error: RADIO_UNITS_ERROR };
    update = { tx_power: Number(f.txPower), radio };
    const ph = Number(f.pathHashMode);
    if (config.path_hash_mode_supported && !Number.isNaN(ph)) update.path_hash_mode = ph;
  } else if (group === 'location') {
    const lat = num(f.lat);
    const lon = num(f.lon);
    if (Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180)
      return { update, error: 'Latitude goes from -90 to 90 and longitude from -180 to 180.' };
    update = { lat, lon, advert_location_source: f.advertLocation };
  } else if (group === 'telemetry') {
    update = {
      telemetry_mode_base: f.telBase,
      telemetry_mode_loc: f.telLoc,
      telemetry_mode_env: f.telEnv,
    };
  } else if (group === 'messaging') {
    update = { multi_acks_enabled: f.multiAcks };
  }
  return { update: changedOnly(update, config), error: null };
}

/** The app-settings part of the Messaging and Announce groups, only values that differ. */
export function appUpdateFor(
  group: 'messaging' | 'announce',
  f: RadioForm,
  app: AppSettings,
  opts: { protect: boolean }
): { update: AppSettingsUpdate; error: string | null } {
  const update: AppSettingsUpdate = {};
  if (group === 'announce') {
    const h = f.advertHours.trim() === '' ? 0 : Number(f.advertHours);
    if (!Number.isInteger(h) || h < 0) return { update, error: 'Enter whole hours (0 = off).' };
    const secs = h * 3600;
    if (secs !== app.advert_interval) update.advert_interval = secs;
    return { update, error: null };
  }
  if (f.floodScope.trim() !== stripScope(app.flood_scope)) update.flood_scope = f.floodScope.trim();
  if (JSON.stringify(f.knownRegions) !== JSON.stringify(app.known_regions ?? []))
    update.known_regions = f.knownRegions;
  if (f.autoResend !== app.auto_resend_channel) update.auto_resend_channel = f.autoResend;
  if (!opts.protect) {
    const n = Number(f.maxContacts);
    if (!Number.isInteger(n) || n < 1 || n > 1000)
      return { update, error: 'Max contacts on radio goes from 1 to 1000.' };
    if (n !== app.max_radio_contacts) update.max_radio_contacts = n;
  }
  return { update, error: null };
}

/** The radio-config fields each group writes. */
export const GROUP_FIELDS: Record<RadioGroup, (keyof RadioForm)[]> = {
  identity: ['name'],
  params: ['txPower', 'freq', 'bw', 'sf', 'cr', 'pathHashMode'],
  location: ['lat', 'lon', 'advertLocation'],
  telemetry: ['telBase', 'telLoc', 'telEnv'],
  messaging: ['multiAcks'],
};

const RADIO_FIELDS = Object.values(GROUP_FIELDS).flat();

/**
 * Pure: the form after a new radio config. Untouched fields take the new value;
 * an unsaved edit in another group survives; the fields in `adopt` (the group
 * just saved) take what the radio now holds.
 */
export function mergeRadioConfig(
  form: RadioForm | null,
  base: RadioForm | null,
  next: RadioForm,
  adopt: ReadonlySet<keyof RadioForm> = new Set()
): RadioForm {
  if (!form) return next;
  const out = { ...form } as Record<keyof RadioForm, unknown>;
  for (const k of RADIO_FIELDS) {
    const edited = base !== null && form[k] !== base[k];
    out[k] = edited && !adopt.has(k) ? form[k] : next[k];
  }
  return out as unknown as RadioForm;
}

export function useRadioForm(config: RadioConfig | null, app: AppSettings | null) {
  const [form, setForm] = useState<RadioForm | null>(() => (config ? formFrom(config, app) : null));
  // What the radio held when the form last read it, to tell edits from old values.
  const base = useRef<RadioForm | null>(config ? formFrom(config, app) : null);
  const adopting = useRef(new Set<keyof RadioForm>());
  const radioKey = useRef(config?.public_key);
  // A new config updates only the radio fields nobody is editing; new app settings
  // only the app fields, so an edit in one group survives a save in another.
  useEffect(() => {
    if (!config) return;
    const next = formFrom(config, app);
    const prev = base.current;
    const adopt = new Set(adopting.current);
    base.current = next;
    adopting.current.clear();
    // Another radio answers now: what was typed for the one before is not meant for it
    const sameRadio = radioKey.current === undefined || radioKey.current === config.public_key;
    radioKey.current = config.public_key;
    setForm((f) => (sameRadio ? mergeRadioConfig(f, prev, next, adopt) : next));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config]);
  useEffect(() => {
    if (app) setForm((f) => (f ? { ...f, ...appPart(app) } : f));
  }, [app]);
  const set = useMemo(
    () =>
      <K extends keyof RadioForm>(key: K, value: RadioForm[K]) =>
        setForm((f) => (f ? { ...f, [key]: value } : f)),
    []
  );
  /** Before a group's save: its fields take the radio's values on the next config. Returns undo. */
  const adopt = useCallback((group: RadioGroup) => {
    const keys = GROUP_FIELDS[group];
    keys.forEach((k) => adopting.current.add(k));
    return () => keys.forEach((k) => adopting.current.delete(k));
  }, []);
  return { form, set, adopt };
}
