import { useCallback, useEffect, useMemo, useState } from 'react';

import { Button } from '../../components/ui/button';
import { toast } from '../../components/ui/sonner';
import type { Channel } from '../../types';
import { isPublicChannelKey } from '../../utils/publicChannel';
import { cn } from '@/lib/utils';
import {
  channelDisplayName,
  channelRadioApi,
  clearChannelSlot,
  putChannelOnRadio,
  refreshChannelSlots,
  type DismissedChannel,
  type RadioSlotMap,
} from '../channelRadio';
import type { ConfirmRequest } from '../ConfirmDialog';
import { Hint } from './bits';

export type SlotState = 'used' | 'empty' | 'unknown';

export interface SlotCell {
  slot: number;
  state: SlotState;
  key: string | null;
  name: string | null;
  /** used slots: shown in the app, removed from the app only, or never in the app */
  where: 'app' | 'dismissed' | 'radio-only' | null;
}

/** The server's slot map, with second slots that hold a key already mapped. */
export type SlotLayout = RadioSlotMap & { others?: Record<string, string> };

/** Pure: the grid cells for slots 0..N-1 from the server's slot map. */
export function slotCells(
  map: SlotLayout | null,
  channels: Pick<Channel, 'key' | 'name' | 'is_hashtag'>[],
  dismissed: Pick<DismissedChannel, 'key' | 'name'>[]
): SlotCell[] {
  if (!map?.known || map.slot_count == null) return [];
  const byKey = new Map(channels.map((c) => [c.key.toUpperCase(), channelDisplayName(c)]));
  const gone = new Map(dismissed.map((d) => [d.key.toUpperCase(), d.name]));
  const bySlot = new Map<number, string>();
  for (const [key, slot] of Object.entries(map.slots)) bySlot.set(slot, key.toUpperCase());
  // a key held twice: the second slot is used too, never shown as empty
  for (const [slot, key] of Object.entries(map.others ?? {}))
    if (!bySlot.has(Number(slot))) bySlot.set(Number(slot), key.toUpperCase());
  const unknown = new Set(map.unknown ?? []);
  const cells: SlotCell[] = [];
  for (let slot = 0; slot < map.slot_count; slot++) {
    const key = bySlot.get(slot) ?? null;
    if (key) {
      const where = byKey.has(key) ? 'app' : gone.has(key) ? 'dismissed' : 'radio-only';
      cells.push({
        slot,
        state: 'used',
        key,
        name: byKey.get(key) ?? gone.get(key) ?? null,
        where,
      });
    } else {
      cells.push({
        slot,
        state: unknown.has(slot) ? 'unknown' : 'empty',
        key: null,
        name: null,
        where: null,
      });
    }
  }
  return cells;
}

/** "12 of 40 used · 28 empty" for the closed section. */
export function slotSummary(map: SlotLayout | null): string {
  if (!map) return 'Reading...';
  if (!map.known || map.slot_count == null) return 'Not read yet';
  const used = Object.keys(map.slots).length + Object.keys(map.others ?? {}).length;
  const unknown = map.unknown?.length ?? 0;
  const empty = map.empty?.length ?? 0;
  return [
    `${used} of ${map.slot_count} used`,
    empty ? `${empty} empty` : '',
    unknown ? `${unknown} not read` : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

const WHERE: Record<NonNullable<SlotCell['where']>, string> = {
  app: 'In the app',
  dismissed: 'Removed from the app (still on the radio)',
  'radio-only': 'Only on the radio',
};

/**
 * Othex: one radio's channel slots as a grid (the main radio's without `radioId`). Put and Clear use the
 * existing one-slot plan + confirm endpoints; Restore brings a channel that
 * was removed from the app back into it (the radio is not changed).
 */
export function SlotMap({
  channels,
  confirm,
  locked,
  radioName,
  radioId = null,
}: {
  channels: Channel[];
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  locked: boolean;
  radioName: string;
  /** One of the profile's other radios; null: the main radio. */
  radioId?: number | null;
}) {
  const [map, setMap] = useState<SlotLayout | null>(null);
  const [dismissed, setDismissed] = useState<DismissedChannel[]>([]);
  const [picked, setPicked] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [putKey, setPutKey] = useState('');

  const load = useCallback(async () => {
    const [m, d] = await Promise.all([
      refreshChannelSlots(radioId),
      channelRadioApi.dismissed().catch(() => [] as DismissedChannel[]),
    ]);
    setMap(m);
    setDismissed(Array.isArray(d) ? d.filter((r) => r && typeof r.key === 'string') : []);
  }, [radioId]);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 30_000);
    return () => window.clearInterval(t);
  }, [load]);

  const cells = useMemo(() => slotCells(map, channels, dismissed), [map, channels, dismissed]);
  const cell = cells.find((c) => c.slot === picked) ?? null;
  const onRadio = new Set(Object.keys(map?.slots ?? {}).map((k) => k.toUpperCase()));
  const notOnRadio = channels.filter((c) => !onRadio.has(c.key.toUpperCase()));
  const canWrite = Boolean(map && map.protect_radio && !map.read_only && !locked && map.known);
  const label = map?.radio_label || radioName;
  const full = Boolean(map?.complete) && (map?.empty?.length ?? 0) === 0;

  const clear = async (c: SlotCell) => {
    if (!c.key || !map) return;
    const name = c.name ?? `the channel ${c.key.slice(0, 6)}`;
    const ok = await confirm({
      title: `Clear slot ${c.slot} on ${label}?`,
      sends: `This empties slot ${c.slot} (${name}) on the radio. Nothing else on the radio changes.`,
      detail: c.where === 'app' ? `${name} stays in the app.` : undefined,
      confirmLabel: `Clear slot ${c.slot}`,
    });
    if (!ok) return;
    setBusy(true);
    try {
      await clearChannelSlot(c.key, c.slot, radioId, map.device);
      toast.success(`Cleared slot ${c.slot} on ${label}`);
    } catch (err) {
      toast.error(`Slot ${c.slot} was not cleared`, {
        description: err instanceof Error ? err.message : undefined,
      });
    } finally {
      setBusy(false);
      void load();
    }
  };

  const restore = async (c: { key: string | null }) => {
    if (!c.key) return;
    setBusy(true);
    try {
      const res = await channelRadioApi.restore(c.key);
      toast.success(`${res.name} is back in the app`);
    } catch (err) {
      toast.error('Not restored', { description: err instanceof Error ? err.message : undefined });
    } finally {
      setBusy(false);
      void load();
    }
  };

  const put = async () => {
    const ch = channels.find((c) => c.key === putKey);
    if (!ch) return;
    setBusy(true);
    try {
      if (await putChannelOnRadio(ch, radioId)) setPutKey('');
    } finally {
      setBusy(false);
      void load();
    }
  };

  // every channel removed from the app, on any radio or none connected (as in 1.0)
  const removed = dismissed.length > 0 && (
    <div className="space-y-2" data-testid="othex-dismissed-channels">
      <p className="text-sm text-foreground">Removed from the app</p>
      <Hint>
        Still on a radio, but kept out of the app. Restore adds one back; no radio changes.
      </Hint>
      <ul className="space-y-1">
        {dismissed.map((d) => (
          <li
            key={d.key}
            className="flex min-h-[44px] flex-wrap items-center justify-between gap-2 rounded-[10px] bg-surface-2 px-3 py-1"
          >
            <span className="min-w-0">
              <span className="block truncate text-sm text-foreground">{d.name || d.key}</span>
              <span className="block text-xs text-muted-foreground">
                {Array.isArray(d.on_radio) && d.on_radio.length
                  ? d.on_radio.map((r) => `${r.radio_label}, slot ${r.slot}`).join('; ')
                  : 'Not on a connected radio now'}
              </span>
            </span>
            <Button
              variant="secondary"
              className="min-h-[44px] shrink-0 font-normal"
              disabled={busy}
              aria-label={`Restore ${d.name || d.key} to the app`}
              onClick={() => void restore(d)}
            >
              Restore
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );

  if (!map)
    return (
      <div className="space-y-3">
        <Hint>Reading the slot map...</Hint>
        {removed}
      </div>
    );
  if (!map.known || map.slot_count == null)
    return (
      <div className="space-y-3">
        <Hint>
          The radio's channel slots have not been read yet. They are read when it connects.
        </Hint>
        {removed}
      </div>
    );

  return (
    <div className="space-y-3" data-testid="othex-slot-map">
      <Hint>
        {slotSummary(map)}. Tap a slot for details.
        {!map.protect_radio &&
          ' The server keeps the slots in step with the app while the radio is not protected.'}
      </Hint>
      <div
        role="listbox"
        aria-label={`Channel slots on ${label}`}
        className="grid grid-cols-4 gap-1.5 sm:grid-cols-6 lg:grid-cols-8"
      >
        {cells.map((c) => (
          <button
            key={c.slot}
            type="button"
            role="option"
            aria-selected={picked === c.slot}
            data-state={c.state}
            onClick={() => setPicked(picked === c.slot ? null : c.slot)}
            className={cn(
              'min-h-[52px] rounded-[10px] px-2 py-1 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              picked === c.slot
                ? 'bg-primary/25'
                : c.state === 'used'
                  ? 'bg-surface-2 hover:bg-accent'
                  : 'bg-transparent hover:bg-accent/60'
            )}
          >
            <span className="block text-[0.7rem] text-muted-foreground">{c.slot}</span>
            <span
              className={cn(
                'block truncate text-xs',
                c.state === 'used' ? 'text-foreground' : 'text-muted-foreground',
                c.where === 'dismissed' && 'opacity-60'
              )}
            >
              {c.state === 'used'
                ? (c.name ?? c.key?.slice(0, 6))
                : c.state === 'unknown'
                  ? 'not read'
                  : 'empty'}
            </span>
          </button>
        ))}
      </div>

      {cell && (
        <div
          className="space-y-2 rounded-[10px] bg-surface-2 px-3 py-3"
          data-testid="othex-slot-detail"
        >
          <p className="text-sm text-foreground">
            Slot {cell.slot}
            {cell.state === 'used' ? ` · ${cell.name ?? 'Unnamed channel'}` : ''}
          </p>
          {cell.state === 'used' ? (
            <>
              <Hint>
                Key {cell.key?.slice(0, 8)}… · {cell.where ? WHERE[cell.where] : ''}
              </Hint>
              <div className="flex flex-wrap gap-2">
                {cell.where === 'dismissed' && (
                  <Button
                    className="min-h-[44px] font-normal"
                    disabled={busy}
                    onClick={() => void restore(cell)}
                  >
                    Restore to the app
                  </Button>
                )}
                {canWrite && cell.slot !== 0 && cell.key && !isPublicChannelKey(cell.key) && (
                  <Button
                    variant="secondary"
                    className="min-h-[44px] font-normal"
                    disabled={busy}
                    onClick={() => void clear(cell)}
                  >
                    Clear slot {cell.slot}
                  </Button>
                )}
              </div>
              {(cell.slot === 0 || (cell.key && isPublicChannelKey(cell.key))) && (
                <Hint>Slot 0 and Public are never cleared.</Hint>
              )}
            </>
          ) : (
            <Hint>
              {cell.state === 'unknown'
                ? 'This slot was not read yet; the server reads it when the radio is idle.'
                : 'Empty. Put a channel on the radio below; the server picks the first empty slot.'}
            </Hint>
          )}
        </div>
      )}

      {canWrite && (
        <div className="space-y-2">
          <p className="text-sm text-foreground">Put a channel on the radio</p>
          {notOnRadio.length === 0 ? (
            <Hint>Every channel in the app is already on the radio.</Hint>
          ) : (
            <div className="flex flex-wrap gap-2">
              <select
                aria-label="Channel to put on the radio"
                className="h-11 min-w-0 flex-1 rounded-[10px] bg-surface-2 px-3 text-sm text-foreground"
                value={putKey}
                onChange={(e) => setPutKey(e.target.value)}
              >
                <option value="">Pick a channel</option>
                {notOnRadio.map((c) => (
                  <option key={c.key} value={c.key}>
                    {channelDisplayName(c)}
                  </option>
                ))}
              </select>
              <Button
                className="min-h-[44px] font-normal disabled:opacity-40"
                disabled={busy || !putKey || full}
                onClick={() => void put()}
              >
                Put on radio
              </Button>
            </div>
          )}
          {full && notOnRadio.length > 0 && <Hint>No empty slot known. Clear one first.</Hint>}
        </div>
      )}
      {removed}
    </div>
  );
}
