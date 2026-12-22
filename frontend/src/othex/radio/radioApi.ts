/** Othex: client for the Radio controls endpoints under /api/othex/radio. */

import { api } from '../../api';
import type { RadioConfig, RadioConfigUpdate } from '../../types';
import { othexDetailText } from '../apiErrors';
import { useOthexData, type RadioWriteStatus } from '../networkApi';

const BASE = './api/othex';

async function call<T>(path: string, signal?: AbortSignal, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    cache: 'no-store',
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    },
    signal,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (body.detail) detail = othexDetailText(body.detail);
    } catch {
      // keep statusText
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

/** What the server runs on its own schedule (GET /othex/status -> scheduler). */
export interface SchedulerCaps {
  mode: 'off' | 'listen' | 'full';
  periodic_advert: boolean;
  periodic_sync: boolean;
  telemetry_collect: boolean;
  message_polling: boolean;
  running?: Record<string, boolean>;
}

/** /othex/status as the Radio page reads it (OthexStatus plus the scheduler). */
export interface RadioPageStatus {
  read_only: boolean;
  protect_radio?: boolean;
  blocked_commands?: unknown[];
  scheduler?: SchedulerCaps;
}

export interface ConnectionState {
  connected: boolean;
  paused: boolean;
  /** Unix seconds when a timed pause ends, or null. */
  pause_until: number | null;
  last_attempt_at: number | null;
  last_ok_at: number | null;
  /** Plain words, only while not connected. */
  last_error: string | null;
  next_attempt_at: number | null;
}

export interface RadioSummary {
  connected: boolean;
  battery_mv: number | null;
  clock: { radio_time: number | null; server_time: number; drift_secs: number | null } | null;
  read_at: number | null;
  slots: { used: number | null; total: number | null };
  contacts: { used: number | null; max: number | null };
  last_advert_time: number | null;
  scheduler: SchedulerCaps;
  connection: ConnectionState;
  protect_radio: boolean;
  read_only: boolean;
}

export interface BackupContact {
  public_key: string;
  name: string | null;
  type: number | null;
  lat: number | null;
  lon: number | null;
  last_advert: number | null;
  on_radio: boolean;
  favorite: boolean;
  share: string | null;
}

export interface RadioBackup {
  format: 'othex-radio-backup';
  version: number;
  exported_at: string;
  device: {
    name: string | null;
    public_key: string | null;
    model: string | null;
    firmware_version: string | null;
    max_contacts: number | null;
    max_channels: number | null;
    [k: string]: unknown;
  };
  share: string | null;
  /** True only on the confirmed export; the plain backup leaves channel keys out. */
  channel_keys?: boolean;
  channel_slots: { slot: number; name: string; key?: string; share?: string | null }[];
  contacts: BackupContact[];
}

/** What the advert confirm told the operator; the server refuses if the radio differs. */
export interface AdvertRequest {
  mode: 'flood' | 'zero_hop';
  device: string;
  location: 'off' | 'current';
  lat: number | null;
  lon: number | null;
}

/** Which kinds of new node the radio adds (used when it does not add every type). */
export interface AutoAddTypes {
  chat: boolean;
  repeater: boolean;
  room: boolean;
  sensor: boolean;
}

/** The radio's auto-add settings as read from it (GET /radio/autoadd). */
export interface AutoAddSettings {
  /** The raw auto-add byte; the save keeps every bit it does not change. */
  config: number;
  overwrite_oldest: boolean;
  types: AutoAddTypes;
  /** 0 any distance, 1 direct only, N up to N-1 hops; null when the radio does not say. */
  max_hops: number | null;
  /** The radio's manual-add setting off; null when the radio does not say. */
  adds_every_type: boolean | null;
  device: string | null;
  /** Unix seconds. */
  read_at: number;
  protect_radio: boolean;
  read_only: boolean;
  /** Writes on and not protected: the server turns "overwrite oldest" on when it loads contacts. */
  server_sets_overwrite: boolean;
  /** Only on a save answer. */
  status?: 'ok' | 'unchanged';
}

/** Only the fields that change; the server refuses if the radio no longer holds `seen`. */
export interface AutoAddSave {
  device: string;
  seen: Pick<AutoAddSettings, 'config' | 'max_hops' | 'adds_every_type'>;
  overwrite_oldest?: boolean;
  types?: Partial<AutoAddTypes>;
  max_hops?: number;
  adds_every_type?: boolean;
}

export const radioApi = {
  summary: (refresh = false, signal?: AbortSignal) =>
    call<RadioSummary>(`/radio/summary${refresh ? '?refresh=true' : ''}`, signal),
  status: (signal?: AbortSignal) => call<RadioPageStatus>('/status', signal),
  connection: (signal?: AbortSignal) => call<ConnectionState>('/radio/connection', signal),
  /** minutes null: paused until resumed by hand. */
  pause: (minutes: number | null) =>
    call<ConnectionState>('/radio/pause', undefined, {
      method: 'POST',
      body: JSON.stringify({ minutes }),
    }),
  resume: () => call<ConnectionState>('/radio/resume', undefined, { method: 'POST' }),
  /** The backup without channel keys or channel links. */
  backup: (signal?: AbortSignal) => call<RadioBackup>('/radio/backup', signal),
  /** The backup with channel keys and links; only after a confirm, bound to that radio. */
  backupExport: (device: string) =>
    call<RadioBackup>('/radio/backup/export', undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, device }),
    }),
  /** Only after the operator confirmed; bound to the confirmed radio; never cached or logged. */
  revealPrivateKey: (device: string) =>
    call<{ private_key: string; reveal_secs: number }>('/radio/private-key/reveal', undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, device }),
    }),
  /** Writes a new identity to the confirmed radio, then reboots it. */
  replacePrivateKey: (device: string, privateKey: string) =>
    call<{ status: string; rebooting: boolean }>('/radio/private-key/replace', undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, device, private_key: privateKey }),
    }),
  /** Sends the advert the operator confirmed. */
  advertise: (req: AdvertRequest) =>
    call<{ status: string }>('/radio/advertise', undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, ...req }),
    }),
  /** What the radio does with nodes it hears for the first time (reads only). */
  autoadd: (signal?: AbortSignal) => call<AutoAddSettings>('/radio/autoadd', signal),
  /** Writes the auto-add settings the operator confirmed, then reads them back. */
  saveAutoadd: (req: AutoAddSave) =>
    call<AutoAddSettings>('/radio/autoadd', undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, ...req }),
    }),
};

/** The calls a Radio controls section makes for one radio. */
export interface RadioOps {
  readConfig: (signal?: AbortSignal) => Promise<RadioConfig>;
  advertise: (req: AdvertRequest) => Promise<{ status: string }>;
  autoadd: (signal?: AbortSignal) => Promise<AutoAddSettings>;
  saveAutoadd: (req: AutoAddSave) => Promise<AutoAddSettings>;
}

export const MAIN_RADIO_OPS: RadioOps = {
  readConfig: () => api.getRadioConfig(),
  advertise: (req) => radioApi.advertise(req),
  autoadd: (signal) => radioApi.autoadd(signal),
  saveAutoadd: (req) => radioApi.saveAutoadd(req),
};

export interface ExtraRadioOps extends RadioOps {
  /** Writes only `update` to the confirmed radio; answers with what it holds afterwards. */
  saveConfig: (device: string, update: RadioConfigUpdate) => Promise<RadioConfig>;
  reboot: (device: string) => Promise<{ status: string }>;
}

/** The same controls for one of the profile's other radios. */
export function extraRadioOps(id: number): ExtraRadioOps {
  const base = `/radios/${id}`;
  const post = <T>(path: string, body: object) =>
    call<T>(`${base}${path}`, undefined, {
      method: 'POST',
      body: JSON.stringify({ confirm: true, ...body }),
    });
  return {
    readConfig: (signal) => call<RadioConfig>(`${base}/config`, signal),
    saveConfig: (device, update) =>
      call<RadioConfig>(`${base}/config`, undefined, {
        method: 'PATCH',
        body: JSON.stringify({ confirm: true, device, update }),
      }),
    reboot: (device) => post('/reboot', { device }),
    advertise: (req) => post('/advertise', req),
    autoadd: (signal) => call<AutoAddSettings>(`${base}/autoadd`, signal),
    saveAutoadd: (req) => post('/autoadd', req),
  };
}

export interface RadioPageState {
  writeStatus: RadioWriteStatus;
  /** null while unknown. */
  protect: boolean | null;
  scheduler: SchedulerCaps | null;
}

/** Pure: the page's lock state from one status answer (fails closed like useRadioWriteStatus). */
export function radioPageState(
  status: RadioPageStatus | null,
  error: string | null,
  loading: boolean
): RadioPageState {
  if (!status) {
    return {
      writeStatus: error ? 'error' : loading ? 'loading' : 'error',
      protect: null,
      scheduler: null,
    };
  }
  const flag = status.read_only;
  const writeStatus: RadioWriteStatus =
    flag === false ? 'writable' : flag === true ? 'read_only' : 'error';
  return {
    writeStatus,
    protect: typeof status.protect_radio === 'boolean' ? status.protect_radio : null,
    scheduler: status.scheduler ?? null,
  };
}

/** One /othex/status read for the Radio page: write lock, protected flag and scheduler. */
export function useRadioPageState(): RadioPageState {
  const st = useOthexData((signal) => radioApi.status(signal), [], 60_000);
  return radioPageState(st.data, st.error, st.loading);
}
