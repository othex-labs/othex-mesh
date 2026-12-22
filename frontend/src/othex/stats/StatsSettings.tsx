import { useEffect, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { useOthexData } from '../networkApi';
import { statsApi, type Diagnostics, type StatsSettings, type TableSpan } from './api';

/**
 * Othex 1.2.0: Settings > Statistics extras. How long raw records stay, and a
 * support snapshot of the stats store (keys cut short, no message text).
 */

function isSettings(v: unknown): v is StatsSettings {
  const s = v as StatsSettings | null;
  return Boolean(s) && typeof s!.obs_keep_days === 'number' && typeof s!.obs_keep_max === 'number';
}

// Saves go one after another, in the order made, from this screen and from one opened
// again meanwhile (two at once could be stored in the other order, keeping the older
// number and pruning by it); only the last one made says what is saved.
let saveQueue: Promise<void> = Promise.resolve();
let lastSave = 0;
/** Saves stored so far, and the newest stored: a read sent before one is older. */
let savesStored = 0;
/** Saves sent so far: a read sent before one may be older than what the server keeps. */
let savesSent = 0;
let lastStored: StatsSettings | null = null;
const storedListeners = new Set<(s: StatsSettings) => void>();
type SaveState = 'idle' | 'saving' | 'saved' | 'error' | 'unsure';
/** The newest save's state, told to every open screen (one opened again meanwhile too). */
let saveState: SaveState = 'idle';
const stateListeners = new Set<(s: SaveState) => void>();
// A save whose answer and read-back were both lost: read again until the server answers.
const READ_BACK_MS = [5000, 15000, 60000];
let readBackTimer: ReturnType<typeof setTimeout> | null = null;

function tell(next: SaveState): void {
  saveState = next;
  stateListeners.forEach((fn) => fn(next));
}

/**
 * Read back what the server keeps after save `mine` (of `days`) lost its answer. False:
 * no answer. For the newest save the read, sent after its answer was lost, is the
 * newest word; for an older one, anything stored meanwhile is newer than it.
 */
async function readBack(mine: number, days: number): Promise<boolean> {
  const before = savesStored;
  const sent = savesSent;
  let now: unknown;
  try {
    now = await statsApi.settings();
  } catch {
    return false;
  }
  if (!isSettings(now)) return false;
  if (mine === lastSave) {
    stored(now);
    tell(now.obs_keep_days === days ? 'saved' : 'error');
  } else if (savesStored === before && savesSent === sent) {
    // Only while no newer save went out since: one whose answer is lost may be kept.
    stored(now);
  }
  return true;
}

function planReadBack(mine: number, days: number, attempt: number): void {
  if (readBackTimer !== null) clearTimeout(readBackTimer);
  readBackTimer = setTimeout(
    () => {
      readBackTimer = null;
      // A newer save made since: it says what is saved.
      if (mine !== lastSave) return;
      void readBack(mine, days).then((ok) => {
        // Still no answer: ask again, unless a newer save took over meanwhile (its own
        // reads run on their own timer).
        if (!ok && mine === lastSave) planReadBack(mine, days, attempt + 1);
      });
    },
    READ_BACK_MS[Math.min(attempt, READ_BACK_MS.length - 1)]
  );
}

/** A save stored: every open screen counts from it, and a read sent before it gives way. */
function stored(next: StatsSettings): void {
  savesStored += 1;
  lastStored = next;
  storedListeners.forEach((fn) => fn(next));
}

/** Tests only. */
export function resetKeepRawRecordsForTests(): void {
  saveQueue = Promise.resolve();
  lastSave = 0;
  savesStored = 0;
  savesSent = 0;
  lastStored = null;
  storedListeners.clear();
  saveState = 'idle';
  stateListeners.clear();
  if (readBackTimer !== null) clearTimeout(readBackTimer);
  readBackTimer = null;
}

/** "Keep raw records N days": 1 to 180, saved on the server. */
export function KeepRawRecords() {
  const [settings, setSettings] = useState<StatsSettings | null>(null);
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState('');
  // A save still on the way, or one not known to be stored, shows on a screen opened again.
  const [state, setState] = useState<SaveState>(
    saveState === 'saving' || saveState === 'unsure' ? saveState : 'idle'
  );
  const shown = useRef<{ settings: StatsSettings | null; draft: string }>({ settings, draft });
  shown.current = { settings, draft };

  useEffect(() => {
    const ctl = new AbortController();
    // Every save stored is what the server keeps now (even one that a newer save,
    // failing, follows); the number typed follows it unless it was changed here.
    const follow = (s: StatsSettings) => {
      const before = shown.current;
      const draft =
        !before.settings || before.draft === String(before.settings.obs_keep_days)
          ? String(s.obs_keep_days)
          : before.draft;
      shown.current = { settings: s, draft }; // a word told right after sees it
      setSettings(s);
      setDraft(draft);
    };
    // "Saved." only while the box shows the number saved, not one typed since.
    const shownAs = (next: SaveState): SaveState => {
      const kept = lastStored ? String(lastStored.obs_keep_days) : null;
      return next === 'saved' && kept !== null && shown.current.draft !== kept ? 'idle' : next;
    };
    const hear = (next: SaveState) => setState(shownAs(next));
    storedListeners.add(follow);
    stateListeners.add(hear);
    // Told between the first render and now (a save begun, or one shown as on the way
    // that has ended since): show it.
    setState((was) =>
      saveState === 'saving' || saveState === 'unsure' || was === 'saving' || was === 'unsure'
        ? shownAs(saveState)
        : was
    );
    const stored = savesStored;
    statsApi.settings(ctl.signal).then(
      (s) => {
        if (!isSettings(s)) {
          setFailed(true);
          return;
        }
        // A save stored while this read was on the way is newer than it.
        const now = savesStored !== stored && lastStored ? lastStored : s;
        setSettings(now);
        setDraft(String(now.obs_keep_days));
      },
      () => {
        if (!ctl.signal.aborted) setFailed(true);
      }
    );
    return () => {
      ctl.abort();
      storedListeners.delete(follow);
      stateListeners.delete(hear);
    };
  }, []);

  if (failed) {
    return (
      <p className="text-sm text-muted-foreground">
        Record keeping settings are not available on this server.
      </p>
    );
  }
  if (!settings) {
    return <p className="text-sm text-muted-foreground">Loading record keeping…</p>;
  }

  const min = settings.obs_keep_min;
  const max = settings.obs_keep_max;
  const n = Number(draft);
  const valid = Number.isInteger(n) && n >= min && n <= max;
  const changed = valid && n !== settings.obs_keep_days;

  const save = () => {
    if (!changed) return;
    const days = n;
    const mine = ++lastSave;
    tell('saving');
    const run = saveQueue.then(async () => {
      try {
        savesSent += 1;
        const next = await statsApi.saveSettings(days);
        if (readBackTimer !== null) clearTimeout(readBackTimer); // stored: nothing to check
        readBackTimer = null;
        if (isSettings(next)) stored(next);
        if (mine !== lastSave) return; // a newer save follows
        // The box follows the number stored unless another was typed while it saved.
        if (isSettings(next) && shown.current.draft === String(days)) {
          shown.current = { settings: next, draft: String(next.obs_keep_days) };
          setDraft(String(next.obs_keep_days));
        }
        tell('saved');
      } catch {
        // The answer was lost, not necessarily the save: read what the server keeps
        // now, before any later save, so no open screen shows a number it does not.
        // No answer to that either: every open screen says so until one comes.
        if (await readBack(mine, days)) return;
        if (mine === lastSave) tell('unsure');
        planReadBack(mine, days, 0);
      }
    });
    saveQueue = run;
    return run;
  };

  return (
    <div className="space-y-2" data-testid="othex-keep-raw">
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <label className="flex min-w-0 flex-col gap-1 text-sm text-muted-foreground">
          Keep raw records (days)
          <input
            type="number"
            inputMode="numeric"
            min={min}
            max={max}
            step={1}
            value={draft}
            aria-invalid={!valid}
            aria-describedby="othex-keep-raw-help"
            onChange={(e) => {
              setDraft(e.target.value);
              setState('idle');
            }}
            className="h-11 w-28 rounded-othex bg-surface-2 px-3 text-base text-foreground tabular-nums"
          />
        </label>
        <Button
          type="submit"
          className="min-h-11 px-4 font-normal"
          disabled={!changed || state === 'saving'}
        >
          {state === 'saving' ? 'Saving' : 'Save'}
        </Button>
      </form>
      <p id="othex-keep-raw-help" className="text-xs text-muted-foreground">
        {valid
          ? `Keeps every packet's hops and route for ${n} day${n === 1 ? '' : 's'}; older ones are pruned within the hour. Daily summaries stay ${settings.daily_keep_days} days and message delivery ${settings.dm_keep_days} days.`
          : `Pick a whole number from ${min} to ${max}.`}
      </p>
      <p role="status" aria-live="polite" className="text-xs text-muted-foreground">
        {state === 'saved'
          ? 'Saved.'
          : state === 'error'
            ? 'Could not save. Try again.'
            : state === 'unsure'
              ? 'No answer from the server; checking whether it saved.'
              : ''}
      </p>
    </div>
  );
}

function when(v: number | string | null): string {
  if (v == null) return '—';
  if (typeof v === 'string') return v;
  return new Date(v * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' });
}

const TABLE_LABELS: Record<string, string> = {
  observations: 'Raw records',
  daily: 'Daily summaries',
  dm_delivery: 'Message delivery',
};

const TYPE_LABELS: Record<string, string> = {
  '1': 'companions',
  '2': 'repeaters',
  '3': 'rooms',
  '4': 'sensors',
};

/** The diagnostics as plain rows, summary first. */
export function diagnosticsRows(d: Diagnostics): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  const c = d.capture;
  rows.push({
    label: 'Capture',
    value: `${c.capturing ? 'on' : 'off'} · ${c.written.toLocaleString()} written · ${c.queued} queued${c.dropped || c.failed ? ` · ${c.dropped} dropped · ${c.failed} failed` : ''}`,
  });
  for (const [name, t] of Object.entries(d.tables ?? {}) as [string, TableSpan][]) {
    rows.push({
      label: TABLE_LABELS[name] ?? name,
      value: `${t.count.toLocaleString()} · ${when(t.oldest)} to ${when(t.newest)} · keep ${t.keep_days} days${t.past_keep ? ` · ${t.past_keep.toLocaleString()} due to prune` : ''}`,
    });
  }
  if (!d.tables) rows.push({ label: 'Stats tables', value: 'not created yet' });
  const types = Object.entries(d.contacts.by_type)
    .map(([k, n]) => `${n} ${TYPE_LABELS[k] ?? `type ${k}`}`)
    .join(', ');
  rows.push({
    label: 'Contacts',
    value: `${d.contacts.total.toLocaleString()}${types ? ` (${types})` : ''}`,
  });
  const t = d.today;
  rows.push({
    label: 'Today',
    value: `${t.heard.toLocaleString()} heard · ${t.packets.toLocaleString()} packets · median ${t.hops_p50 == null ? '—' : `${t.hops_p50} hops`} · SNR ${t.snr_p50 == null ? '—' : `${t.snr_p50} dB`}`,
  });
  if (t.top_carriers.length) {
    rows.push({
      label: 'Top carriers',
      value: t.top_carriers.map((r) => `${r.key} (${r.carried})`).join(', '),
    });
  }
  rows.push({ label: 'Outside lookups', value: d.analyzer_lookups ? 'on' : 'off' });
  return rows;
}

/** Diagnostics of the stats store, with a copy button for support. */
export function DiagnosticsView() {
  const [open, setOpen] = useState(false);
  const diag = useOthexData<Diagnostics>((signal) => statsApi.diagnostics(signal), [], 0, {
    paused: !open,
  });
  const [copied, setCopied] = useState<'idle' | 'done' | 'failed'>('idle');

  if (!open) {
    return (
      <Button
        type="button"
        variant="secondary"
        className="min-h-11 px-4 font-normal"
        onClick={() => setOpen(true)}
      >
        Show diagnostics
      </Button>
    );
  }

  const text = diag.data ? JSON.stringify(diag.data, null, 2) : '';
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied('done');
    } catch {
      setCopied('failed');
    }
  };

  return (
    <div className="space-y-3" data-testid="othex-diagnostics">
      {diag.error ? (
        <p className="text-sm text-muted-foreground">
          Diagnostics did not load. {diag.error}{' '}
          <button type="button" className="min-h-11 text-primary" onClick={diag.retry}>
            Retry
          </button>
        </p>
      ) : !diag.data ? (
        <p className="text-sm text-muted-foreground">Loading diagnostics…</p>
      ) : (
        <>
          <dl className="space-y-1 text-sm">
            {diagnosticsRows(diag.data).map((r) => (
              <div key={r.label} className="flex flex-wrap justify-between gap-x-3">
                <dt className="text-muted-foreground">{r.label}</dt>
                <dd className="min-w-0 text-right text-foreground tabular-nums [overflow-wrap:anywhere]">
                  {r.value}
                </dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" className="min-h-11 px-4 font-normal" onClick={copy}>
              {copied === 'done' ? (
                <Check className="mr-2 h-4 w-4" aria-hidden="true" />
              ) : (
                <Copy className="mr-2 h-4 w-4" aria-hidden="true" />
              )}
              Copy diagnostics
            </Button>
            <span role="status" aria-live="polite" className="text-xs text-muted-foreground">
              {copied === 'done'
                ? 'Copied.'
                : copied === 'failed'
                  ? 'Could not copy. Select the text below instead.'
                  : 'Keys are cut short; no positions and no message text.'}
            </span>
          </div>
          <details className="text-xs text-muted-foreground">
            <summary className="min-h-11 cursor-pointer py-3">Show as text</summary>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-othex bg-surface-1 p-3 [overflow-wrap:anywhere]">
              {text}
            </pre>
          </details>
        </>
      )}
    </div>
  );
}
