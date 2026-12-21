import { useEffect, useState, useSyncExternalStore } from 'react';
import { createRoot, type Root } from 'react-dom/client';

import { Button } from '../components/ui/button';
import { Checkbox } from '../components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '../components/ui/dialog';
import { Label } from '../components/ui/label';
import { toast } from '../components/ui/sonner';
import type { Channel } from '../types';
import { othexHandleApiError } from './apiErrors';
import { confirmRadioAction } from './ConfirmDialog';
import { getChosenRadio } from './radioChoice';
import { useChosenRadio } from './useRadios';
import { CHANNEL_SLOTS_EVENT, onOthexChatEvent } from './chat/chatEvents';

/**
 * Othex: "Put on radio" and "Remove from app and radio" for a protected radio.
 *
 * The server never writes the radio's channel slots by itself while the radio is
 * protected. These are the operator's own one-slot actions: each reads the slots
 * fresh, asks first, writes one slot, and reads it back (app/othex/chanradio.py).
 * The on/not-on-radio status comes from the slot map the server already holds,
 * so showing it never reads the radio.
 */

const BASE = './api/othex/channels';
/** Slot writes are bound to the radio the operator confirmed; none known, none sent. */
const NO_DEVICE = 'The radio did not say which radio it is, so nothing was written. Try again.';
const REFRESH_MS = 30_000;

export interface RadioSlotMap {
  radio_id: number | null;
  radio_label: string;
  /** The connected radio's identity; a clear is refused if another radio is connected. */
  device?: string | null;
  /** False while the radio is offline or its slots were not read yet. */
  known: boolean;
  protect_radio: boolean;
  read_only: boolean;
  /** Channel key (upper-case hex) -> slot. */
  slots: Record<string, number>;
  /** Slot layout from the last read (null while not known). */
  slot_count?: number | null;
  empty?: number[];
  unknown?: number[];
  complete?: boolean;
}

interface PutPlan {
  radio_id: number | null;
  radio_label: string;
  channel_name: string;
  /** The radio read just now; the write is refused if another radio is connected. */
  device?: string | null;
  on_radio: boolean;
  slot: number;
}

interface PutResult {
  radio_id: number | null;
  radio_label: string;
  status: 'written' | 'already';
  slot: number;
}

export interface DismissedChannel {
  key: string;
  name: string;
  dismissed_at: number;
  on_radio: { radio_id: number | null; radio_label: string; slot: number }[];
}

export class ChannelRadioError extends Error {
  constructor(
    public status: number,
    message: string
  ) {
    super(message);
    this.name = 'ChannelRadioError';
  }
}

async function request<T>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: {
      Accept: 'application/json',
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = '';
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (typeof data.detail === 'string') detail = data.detail;
    } catch {
      // keep the status line
    }
    othexHandleApiError(res.status, detail);
    throw new ChannelRadioError(res.status, detail || res.statusText || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : 'Something went wrong';
}

/** "#name" for hashtag channels, the name as-is otherwise. */
export function channelDisplayName(channel: Pick<Channel, 'name' | 'is_hashtag'>): string {
  return channel.is_hashtag && !channel.name.startsWith('#') ? `#${channel.name}` : channel.name;
}

export function putConfirmText(name: string, slot: number, radio: string): string {
  return `Writes ${name} into empty slot ${slot} on ${radio}. Nothing else on the radio changes.`;
}

// ------------------------------------------------------------------ slot map store

const maps = new Map<string, RadioSlotMap>();
/** Latest request per radio: an older answer never overwrites a newer one. */
const generations = new Map<string, number>();
/** Channel keys with a delete dialog or clear in progress. */
const deleting = new Set<string>();
const listeners = new Set<() => void>();
let version = 0;

function mapKey(radioId: number | null): string {
  return radioId === null ? 'main' : String(radioId);
}

function emit(): void {
  version += 1;
  for (const fn of listeners) fn();
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function getVersion(): number {
  return version;
}

/** Ask the server for its slot map (no radio reads). Null when it cannot be had. */
export async function refreshChannelSlots(
  radioId: number | null = getChosenRadio()
): Promise<RadioSlotMap | null> {
  const k = mapKey(radioId);
  const gen = (generations.get(k) ?? 0) + 1;
  generations.set(k, gen);
  const current = () => generations.get(k) === gen;
  try {
    const q = radioId === null ? '' : `?radio_id=${radioId}`;
    const map = await request<RadioSlotMap>('GET', `/radio-slots${q}`);
    if (current()) maps.set(k, map);
    return map;
  } catch {
    if (current()) maps.delete(k);
    return null;
  } finally {
    if (current()) emit();
  }
}

// A radio's slots changed (this or another device): refresh the maps held for it
// now instead of waiting for the next periodic refresh.
let slotEvents = 0;
const getSlotEvents = () => slotEvents;

/** Counts slot changes on any radio, shown or not (auto pick asks again on each). */
export function useChannelSlotEvents(): number {
  return useSyncExternalStore(subscribe, getSlotEvents, getSlotEvents);
}

onOthexChatEvent(CHANNEL_SLOTS_EVENT, (data) => {
  slotEvents++;
  emit();
  const id = (data as { radio_id?: unknown } | null)?.radio_id;
  for (const [k, map] of [...maps]) {
    if (typeof id === 'number' && map.radio_id !== id) continue;
    void refreshChannelSlots(k === 'main' ? null : Number(k));
  }
});

/** Test helper. */
export function resetChannelRadioState(): void {
  maps.clear();
  generations.clear();
  deleting.clear();
  armed = false;
  emit();
}

/** The chosen radio's slot map (main radio when none is chosen); refreshed while mounted. */
export function useChannelSlots(): RadioSlotMap | null {
  const radioId = useChosenRadio();
  useSyncExternalStore(subscribe, getVersion, getVersion);
  useEffect(() => {
    void refreshChannelSlots(radioId);
    const timer = window.setInterval(() => void refreshChannelSlots(radioId), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [radioId]);
  return maps.get(mapKey(radioId)) ?? null;
}

// ------------------------------------------------------------------ put on radio

/**
 * Read the slots (server side), ask with the exact slot and radio, then write.
 * Resolves true when the channel is on the radio afterwards.
 */
export async function putChannelOnRadio(
  channel: Pick<Channel, 'key' | 'name' | 'is_hashtag'>,
  radioId: number | null = getChosenRadio()
): Promise<boolean> {
  const name = channelDisplayName(channel);
  const key = channel.key.toUpperCase();
  const reading = toast.loading(`Reading the radio's channel slots for ${name}...`);
  let plan: PutPlan;
  try {
    plan = await request<PutPlan>('POST', `/${key}/put-on-radio/plan`, { radio_id: radioId });
  } catch (err) {
    toast.dismiss(reading);
    toast.error(`${name} was not put on the radio`, { description: errorText(err) });
    return false;
  }
  toast.dismiss(reading);
  if (plan.on_radio) {
    toast.success(`${name} is already on ${plan.radio_label} (slot ${plan.slot})`);
    void refreshChannelSlots(radioId);
    return true;
  }
  if (!plan.device) {
    toast.error(`${name} was not put on the radio`, { description: NO_DEVICE });
    return false;
  }
  // the name the server will write, as it reads it now
  const planned = channelDisplayName({ name: plan.channel_name, is_hashtag: channel.is_hashtag });
  const ok = await confirmRadioAction({
    title: `Put ${planned} on ${plan.radio_label}?`,
    sends: putConfirmText(planned, plan.slot, plan.radio_label),
    confirmLabel: `Put ${planned} on radio`,
  });
  if (!ok) return false;
  try {
    const res = await request<PutResult>('POST', `/${key}/put-on-radio`, {
      radio_id: radioId,
      slot: plan.slot,
      device: plan.device,
      name: plan.channel_name, // refused if renamed since this confirm
    });
    toast.success(
      res.status === 'already'
        ? `${name} is already on ${res.radio_label} (slot ${res.slot})`
        : `${name} is on ${res.radio_label} in slot ${res.slot}`
    );
    return true;
  } catch (err) {
    toast.error(`${name} was not put on the radio`, { description: errorText(err) });
    return false;
  } finally {
    void refreshChannelSlots(radioId);
  }
}

/** Channel info pane: on/not-on-radio status and the Put on radio button. */
export function OthexChannelRadioRow({ channel }: { channel: Channel }) {
  const radioId = useChosenRadio();
  const map = useChannelSlots();
  const [busy, setBusy] = useState(false);
  if (!map || !map.protect_radio || map.read_only) return null;
  const slot = map.known ? map.slots[channel.key.toUpperCase()] : undefined;
  const label = map.radio_label;
  const status = !map.known
    ? `${label}: channel slots not read yet`
    : slot !== undefined
      ? `On ${label}, slot ${slot}`
      : `Not on ${label}`;
  return (
    <div className="px-5 py-3 border-b border-border" data-testid="othex-channel-radio">
      <p
        className="text-sm text-muted-foreground"
        role="status"
        data-state={!map.known ? 'unknown' : slot !== undefined ? 'on' : 'off'}
      >
        {status}
      </p>
      {map.known && slot === undefined && (
        <>
          <Button
            className="mt-2 min-h-[48px] w-full font-normal sm:w-auto"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await putChannelOnRadio(channel, radioId);
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? 'Working...' : 'Put on radio'}
          </Button>
          <p className="mt-1 text-xs text-muted-foreground">
            Sending on this channel needs it on the radio. This writes it into one empty slot and
            asks first.
          </p>
        </>
      )}
    </div>
  );
}

/** True when the Othex row above replaces the core app's "On Radio" badge. */
export function useOthexChannelRadioActive(): boolean {
  const map = useChannelSlots();
  return Boolean(map?.protect_radio && !map.read_only);
}

// ------------------------------------------------------------------ new channel modal

let armed = false;

/** NewMessageModal: put the next created channel on the radio (one shot). */
export function othexArmPutOnRadio(on: boolean): void {
  armed = on;
}

/** useContactsAndChannels: called with the channel the server just created. */
export function othexAfterChannelCreated(created: Pick<Channel, 'key' | 'name' | 'is_hashtag'>) {
  if (!armed) return;
  armed = false;
  // after the add-channel dialog closes: reads the slots, then asks first
  void putChannelOnRadio(created);
}

export function OthexPutOnRadioOption({
  tab,
  checked,
  onCheckedChange,
}: {
  tab: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
}) {
  const map = useChannelSlots();
  if (tab !== 'hashtag' && tab !== 'new-channel') return null;
  if (!map?.protect_radio || map.read_only) return null;
  return (
    <div className="flex items-center justify-end space-x-2" data-testid="othex-put-on-radio">
      <Label
        htmlFor="othex-put-on-radio"
        className="cursor-pointer py-3 text-sm font-normal text-muted-foreground"
      >
        Also put it on the radio
      </Label>
      <Checkbox
        id="othex-put-on-radio"
        className="h-5 w-5"
        checked={checked}
        onCheckedChange={(value) => onCheckedChange(value === true)}
      />
    </div>
  );
}

// ------------------------------------------------------------------ delete

export type DeleteChoice = 'cancel' | 'app-only' | 'radio';

interface DeleteRequest {
  name: string;
  slot: number;
  radio: string;
}

function DeleteChoiceView({
  request: req,
  onFinish,
}: {
  request: DeleteRequest | null;
  onFinish: (choice: DeleteChoice) => void;
}) {
  return (
    <Dialog open={req !== null} onOpenChange={(open) => !open && onFinish('cancel')}>
      <DialogContent className="max-w-md" data-testid="othex-delete-channel">
        <DialogHeader>
          <DialogTitle className="font-normal">Delete {req?.name}?</DialogTitle>
          <DialogDescription>
            {req?.name} is on {req?.radio} in slot {req?.slot}. Message history is kept either way.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-2">
          <Button
            className="h-auto min-h-[48px] whitespace-normal font-normal"
            onClick={() => onFinish('app-only')}
          >
            Remove from app only
          </Button>
          <p className="text-xs text-muted-foreground">
            The radio keeps it in slot {req?.slot}. It stays out of the app until you add it again.
          </p>
          <Button
            variant="secondary"
            className="h-auto min-h-[56px] flex-col items-center gap-0.5 whitespace-normal py-2 font-normal"
            onClick={() => onFinish('radio')}
            aria-label="Remove from app and radio"
            aria-describedby="othex-delete-radio-sub"
          >
            <span aria-hidden="true">Remove from app and radio</span>
            <span id="othex-delete-radio-sub" className="text-[0.8125rem] text-muted-foreground">
              Clears slot {req?.slot} on {req?.radio}
            </span>
          </Button>
          <Button
            variant="ghost"
            className="min-h-[48px] font-normal"
            onClick={() => onFinish('cancel')}
          >
            Cancel
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

let host: { el: HTMLElement; root: Root } | null = null;
let pendingChoice: ((choice: DeleteChoice) => void) | null = null;

function renderDeleteHost(req: DeleteRequest | null): void {
  if (!host || !host.el.isConnected) {
    const el = document.createElement('div');
    el.setAttribute('data-othex-delete-host', '');
    document.body.appendChild(el);
    host = { el, root: createRoot(el) };
  }
  host.root.render(<DeleteChoiceView request={req} onFinish={finishDelete} />);
}

function finishDelete(choice: DeleteChoice): void {
  const resolve = pendingChoice;
  pendingChoice = null;
  renderDeleteHost(null);
  resolve?.(choice);
}

export function chooseChannelDelete(req: DeleteRequest): Promise<DeleteChoice> {
  if (typeof document === 'undefined') return Promise.resolve('cancel');
  pendingChoice?.('cancel');
  return new Promise<DeleteChoice>((resolve) => {
    pendingChoice = resolve;
    renderDeleteHost(req);
  });
}

/**
 * useContactsAndChannels: before deleting a channel the chosen radio holds, offer
 * to clear its slot too. 'cancel' = stop; 'app-only' / 'cleared' = go on and
 * delete in the app; null = not on the radio (the core app asks as usual).
 */
export async function othexConfirmChannelDelete(
  key: string,
  channel?: Pick<Channel, 'name' | 'is_hashtag'> | null
): Promise<'cancel' | 'app-only' | 'cleared' | null> {
  const k = key.toUpperCase();
  if (deleting.has(k)) return 'cancel'; // already being deleted: one at a time
  deleting.add(k);
  try {
    return await confirmChannelDelete(k, channel);
  } finally {
    deleting.delete(k);
  }
}

async function confirmChannelDelete(
  key: string,
  channel?: Pick<Channel, 'name' | 'is_hashtag'> | null
): Promise<'cancel' | 'app-only' | 'cleared' | null> {
  const radioId = getChosenRadio();
  const map = await refreshChannelSlots(radioId);
  if (!map || !map.protect_radio || map.read_only || !map.known) return null;
  const slot = map.slots[key.toUpperCase()];
  if (slot === undefined || slot === 0) return null;
  const name = channel ? channelDisplayName(channel) : 'this channel';
  const choice = await chooseChannelDelete({ name, slot, radio: map.radio_label });
  if (choice === 'cancel') return 'cancel';
  if (choice === 'app-only') return 'app-only';
  try {
    if (!map.device) throw new Error(NO_DEVICE);
    await request('POST', `/${key}/clear-from-radio`, {
      radio_id: radioId,
      slot,
      device: map.device,
    });
    toast.success(`Cleared slot ${slot} on ${map.radio_label}`);
    return 'cleared';
  } catch (err) {
    toast.error(`${name} was not deleted`, {
      description: `${errorText(err)} It is still in the app.`,
    });
    return 'cancel';
  } finally {
    void refreshChannelSlots(radioId);
  }
}

/**
 * Radio page slot map: clear one slot after the operator confirmed it. The
 * server checks the slot still holds this key and refuses slot 0 and Public.
 */
export async function clearChannelSlot(
  key: string,
  slot: number,
  radioId: number | null,
  device?: string | null
): Promise<void> {
  try {
    if (!device) throw new Error(NO_DEVICE);
    await request('POST', `/${key.toUpperCase()}/clear-from-radio`, {
      radio_id: radioId,
      slot,
      device,
    });
  } finally {
    void refreshChannelSlots(radioId);
  }
}

// ------------------------------------------------------------------ dismissed list

export const channelRadioApi = {
  dismissed: () => request<DismissedChannel[]>('GET', '/dismissed'),
  restore: (key: string) =>
    request<{ status: string; key: string; name: string }>(
      'POST',
      `/dismissed/${key.toUpperCase()}/restore`
    ),
};

/** Radio page: radio channels removed from the app only, with Restore. */
export function DismissedRadioChannels() {
  const [rows, setRows] = useState<DismissedChannel[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = () =>
    channelRadioApi
      .dismissed()
      .then((data) => {
        setRows(
          Array.isArray(data)
            ? data
                .filter((row) => row && typeof row.key === 'string')
                .map((row) => ({
                  ...row,
                  name: typeof row.name === 'string' ? row.name : row.key,
                  on_radio: Array.isArray(row.on_radio) ? row.on_radio : [],
                }))
            : []
        );
        setError(null);
      })
      .catch((err) => setError(errorText(err)));

  useEffect(() => {
    void load();
  }, []);

  return (
    <section className="space-y-3" aria-label="Channels removed from the app">
      <div>
        <h2 className="text-base font-normal text-foreground">Channels removed from the app</h2>
        <p className="text-sm text-muted-foreground">
          Still on the radio, but kept out of the app. Restore adds one back here; the radio is not
          changed.
        </p>
      </div>
      <div data-testid="othex-dismissed-channels">
        {error ? (
          <p className="text-sm text-muted-foreground">{error}</p>
        ) : rows === null ? (
          <p className="text-sm text-muted-foreground">Loading...</p>
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">None.</p>
        ) : (
          <ul className="space-y-2">
            {rows.map((row) => (
              <li
                key={row.key}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-card p-3"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm text-foreground">{row.name}</p>
                  <p className="text-xs text-muted-foreground">
                    {row.on_radio.length
                      ? row.on_radio.map((r) => `${r.radio_label}, slot ${r.slot}`).join('; ')
                      : 'Not on a connected radio now'}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  className="min-h-[44px] font-normal"
                  disabled={busy !== null}
                  onClick={async () => {
                    setBusy(row.key);
                    try {
                      const res = await channelRadioApi.restore(row.key);
                      toast.success(`${res.name} is back in the app`);
                      await load();
                    } catch (err) {
                      toast.error('Not restored', { description: errorText(err) });
                    } finally {
                      setBusy(null);
                    }
                  }}
                >
                  {busy === row.key ? 'Restoring...' : 'Restore'}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
