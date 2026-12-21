import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { cn } from '@/lib/utils';

import { Banner, EmptyState, Sparkline, StatusPill, TONE_DOT, type Tone } from '../ui';
import {
  botApi,
  decisionLabel,
  type DayOutcomes,
  type LogEntry,
  type LogKind,
  type TotalsResponse,
} from './api';

const POLL_MS = 3000;
const STALE_MS = 30_000;
const PAGE = 100;
const KEEP = 400;

export const KIND_LABEL: Record<LogKind, string> = {
  answered: 'Answered',
  skipped: 'Skipped',
  failed: 'Failed',
  test: 'Test',
  queued: 'Queued',
};
const KIND_TONE: Record<LogKind, Tone> = {
  answered: 'ok',
  skipped: 'off',
  failed: 'warn',
  test: 'info',
  queued: 'info',
};
const FILTERS: LogKind[] = ['answered', 'skipped', 'failed', 'test'];

export function entryKind(e: LogEntry): LogKind {
  if (e.kind) return e.kind;
  if (e.test) return 'test';
  if (e.decision === 'replied') return 'answered';
  if (e.decision === 'queued') return 'queued';
  if (e.decision === 'error') return 'failed';
  return 'skipped';
}

function clock(at: number): string {
  return new Date(at * 1000).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function sinceText(ms: number): string {
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s ago`;
  return `${Math.round(s / 60)} min ago`;
}

// ------------------------------------------------------------------ totals

/** Answered / skipped / failed per day as stacked rows, newest first. */
export function DailyTotals({ totals }: { totals: TotalsResponse | null }) {
  const days: DayOutcomes[] = totals?.outcomes ?? [];
  const llmByDay = new Map((totals?.days ?? []).map((d) => [d.day, d]));
  if (!totals || days.length === 0) {
    return <p className="text-sm text-muted-foreground">No commands heard in the last 7 days.</p>;
  }
  const max = Math.max(1, ...days.map((d) => d.answered + d.skipped + d.failed));
  const trend = days
    .slice()
    .reverse()
    .map((d) => d.answered);
  return (
    <div className="flex flex-col gap-2" data-testid="bot-daily">
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-foreground">
          {days.length === 1 ? 'Today' : `Last ${days.length} days`}
        </p>
        {trend.length > 1 ? (
          <Sparkline values={trend} tone="ok" label="Answered per day, oldest first" />
        ) : null}
      </div>
      <ul className="flex flex-col gap-2">
        {days.map((d) => {
          const total = d.answered + d.skipped + d.failed;
          const llm = llmByDay.get(d.day);
          const seg = (n: number, tone: Tone) =>
            n ? (
              <span
                className={cn('h-full', TONE_DOT[tone])}
                style={{ width: `${(n / max) * 100}%` }}
              />
            ) : null;
          return (
            <li key={d.day} className="flex flex-col gap-1">
              <div className="flex items-baseline justify-between gap-3 text-xs">
                <span className="text-foreground">{d.day}</span>
                <span className="tabular-nums text-muted-foreground">
                  {d.answered} answered · {d.skipped} skipped
                  {d.failed ? ` · ${d.failed} failed` : ''}
                  {llm && llm.llm_calls ? ` · ${llm.llm_calls} LLM` : ''}
                </span>
              </div>
              <div
                className="flex h-2 w-full overflow-hidden rounded-full bg-muted"
                role="img"
                aria-label={`${d.day}: ${total} heard, ${d.answered} answered, ${d.skipped} skipped, ${d.failed} failed`}
              >
                {seg(d.answered, 'ok')}
                {seg(d.skipped, 'off')}
                {seg(d.failed, 'warn')}
              </div>
            </li>
          );
        })}
      </ul>
      <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
        {(['ok', 'off', 'warn'] as Tone[]).map((t, i) => (
          <span key={t} className="inline-flex items-center gap-1.5">
            <span className={cn('inline-block h-2 w-2 rounded-full', TONE_DOT[t])} />
            {['Answered', 'Skipped', 'Failed'][i]}
          </span>
        ))}
      </div>
      <p className="text-xs text-muted-foreground">
        LLM today: {totals.today.llm_calls} calls, {totals.today.tokens_in} in /{' '}
        {totals.today.tokens_out} out, ${totals.today.cost.toFixed(4)}. {totals.price_note}
      </p>
    </div>
  );
}

// ------------------------------------------------------------------ activity log

function Entry({ e }: { e: LogEntry }) {
  const kind = entryKind(e);
  return (
    <li className="flex flex-col gap-1 rounded-[10px] bg-muted/40 px-3 py-2" data-kind={kind}>
      <div className="flex flex-wrap items-center gap-2">
        <StatusPill tone={KIND_TONE[kind]}>{KIND_LABEL[kind]}</StatusPill>
        <span className="text-xs text-muted-foreground">
          {e.test ? 'test' : 'live'} · {clock(e.at)} · {e.where || 'DM'}
        </span>
      </div>
      <p className="break-words text-sm text-foreground">
        <span className="text-muted-foreground">{e.sender || 'Someone'}:</span> {e.text}
      </p>
      {e.reply ? (
        <p className="break-words text-sm text-foreground">
          <span className="text-muted-foreground">Bot:</span> {e.reply}
        </p>
      ) : null}
      <p className="text-xs text-muted-foreground">
        {decisionLabel(e.decision)}
        {e.reason ? `: ${e.reason}` : ''}
        {e.rule ? ` · rule ${e.rule}` : ''}
        {e.note ? ` · ${e.note}` : ''}
      </p>
    </li>
  );
}

/** Entries newest first, each id once (a later copy replaces an earlier one). */
export function mergeById(prev: LogEntry[], more: LogEntry[]): LogEntry[] {
  const byId = new Map<number, LogEntry>();
  for (const e of prev) byId.set(e.id, e);
  for (const e of more) byId.set(e.id, e);
  return [...byId.values()].sort((a, b) => b.id - a.id);
}

/**
 * Othex bot: the activity log. Filter pills by outcome and place, polling
 * with a "last updated" line; when polling stops working it says so and
 * offers Retry.
 */
export function ActivityPanel({ onNewEntries }: { onNewEntries?: () => void }) {
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [kinds, setKinds] = useState<LogKind[]>([]);
  const [where, setWhere] = useState('all');
  const [lastOk, setLastOk] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [olderDone, setOlderDone] = useState(false);
  const lastId = useRef(0);
  const gen = useRef(0);
  const polling = useRef(false);
  const loadingOlder = useRef(false);
  const onNew = useRef(onNewEntries);
  onNew.current = onNewEntries;

  const poll = useCallback(
    async (reset = false) => {
      const mine = gen.current;
      // One poll at a time (a slow one and the next tick would ask with the
      // same cursor); a reset for a new filter always runs.
      if (polling.current && !reset) return;
      polling.current = true;
      try {
        const res = await botApi.getLog({
          after: reset ? 0 : lastId.current,
          limit: PAGE,
          kinds,
        });
        if (mine !== gen.current) return;
        setLastOk(Date.now());
        setFailed(false);
        if (reset) {
          setEntries(mergeById([], res.entries));
          setOlderDone(res.entries.length < PAGE);
        } else if (res.entries.length) {
          setEntries((prev) => mergeById(prev, res.entries).slice(0, KEEP));
          onNew.current?.();
        }
        if (res.entries.length) {
          lastId.current = Math.max(lastId.current, ...res.entries.map((e) => e.id));
        }
      } catch {
        if (mine === gen.current) setFailed(true);
      } finally {
        if (mine === gen.current) polling.current = false;
      }
    },
    [kinds]
  );

  useEffect(() => {
    gen.current += 1;
    lastId.current = 0;
    polling.current = false;
    loadingOlder.current = false;
    void poll(true);
    const timer = window.setInterval(() => {
      setNow(Date.now());
      void poll(false);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [poll]);

  const loadOlder = async () => {
    const oldest = entries[entries.length - 1];
    if (!oldest || loadingOlder.current) return;
    const mine = gen.current;
    loadingOlder.current = true;
    try {
      const res = await botApi.getLog({ before: oldest.id, limit: PAGE, kinds });
      // The filter changed meanwhile: this page belongs to the old one.
      if (mine !== gen.current) return;
      setEntries((prev) => mergeById(prev, res.entries));
      if (res.entries.length < PAGE) setOlderDone(true);
    } catch {
      if (mine === gen.current) setFailed(true);
    } finally {
      if (mine === gen.current) loadingOlder.current = false;
    }
  };

  const places = useMemo(() => {
    const set = new Set<string>();
    for (const e of entries) set.add(e.where || 'DM');
    return [...set].sort();
  }, [entries]);
  const shown = where === 'all' ? entries : entries.filter((e) => (e.where || 'DM') === where);

  const stale = lastOk !== null && now - lastOk > STALE_MS;
  const toggleKind = (k: LogKind) =>
    setKinds((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]));

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap gap-2" role="group" aria-label="Show only">
        {FILTERS.map((k) => {
          const on = kinds.includes(k);
          return (
            <button
              key={k}
              type="button"
              aria-pressed={on}
              onClick={() => toggleKind(k)}
              className={cn(
                'inline-flex min-h-[44px] items-center gap-2 rounded-full px-4 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                on ? 'bg-primary text-primary-foreground' : 'bg-muted text-muted-foreground'
              )}
            >
              <span className={cn('inline-block h-2 w-2 rounded-full', TONE_DOT[KIND_TONE[k]])} />
              {KIND_LABEL[k]}
            </button>
          );
        })}
        <select
          aria-label="Where"
          value={where}
          onChange={(e) => setWhere(e.target.value)}
          className="min-h-[44px] rounded-full bg-muted px-4 text-sm text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <option value="all">Everywhere</option>
          {places.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      </div>
      {failed || stale ? (
        <Banner
          tone="warn"
          className="rounded-[10px]"
          action={{ label: 'Retry', onClick: () => void poll(entries.length === 0) }}
        >
          {lastOk
            ? `Not updated since ${sinceText(now - lastOk)}. The server may be busy.`
            : 'Could not load the activity log.'}
        </Banner>
      ) : (
        <p className="text-xs text-muted-foreground" aria-live="polite" data-testid="log-updated">
          {lastOk ? `Updated ${clock(lastOk / 1000)}` : 'Loading…'}
        </p>
      )}
      {shown.length === 0 ? (
        lastOk ? (
          <EmptyState
            text={
              kinds.length || where !== 'all'
                ? 'Nothing matches these filters.'
                : 'No activity yet. Run a test, or wait for a command on the mesh.'
            }
          />
        ) : null
      ) : (
        <ol className="flex flex-col gap-2" aria-label="Activity, newest first">
          {shown.map((e) => (
            <Entry key={e.id} e={e} />
          ))}
        </ol>
      )}
      {entries.length > 0 && !olderDone ? (
        <button
          type="button"
          onClick={() => void loadOlder()}
          className="min-h-[44px] self-start rounded-[10px] bg-muted px-4 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          Show older
        </button>
      ) : null}
    </div>
  );
}
