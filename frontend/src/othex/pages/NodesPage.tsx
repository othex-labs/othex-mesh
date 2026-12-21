import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Copy,
  ExternalLink,
  MapPin,
  MessageSquare,
  Radar,
  Route,
  Search,
  Star,
  TerminalSquare,
} from 'lucide-react';

import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import { useDistanceUnit } from '../../contexts/DistanceUnitContext';
import { formatDistance, parsePathHops } from '../../utils/pathUtils';
import { api } from '../../api';
import { cn } from '@/lib/utils';
import { openMapFocus, openNodePage, navigateOthex, useOthexShellContext } from '../nav';
import { openOthexPage } from '../navStore';
import {
  analyzerNodeUrl,
  NODE_NOTE_MAX,
  othexApi,
  useOthexData,
  type AdvertPath,
  type DirectoryNode,
  type NodeDetail,
  type NodeLink,
  type NodeMeta,
  type SignalHistory,
} from '../networkApi';
import {
  fmt,
  nodeTypeLabel,
  QUALITY_COLORS,
  shareString,
  shortKey,
  snrQuality,
  timeAgo,
} from '../format';
import { copyText } from '../CopyMessageButton';
import { confirmRadioAction, NOT_SENT_MESSAGE } from '../ConfirmDialog';
import { HopChain, hopChainFromPath, type HopChainNode } from '../HopChain';
import {
  distanceKm,
  favoriteSet,
  filterCounts,
  filterNodeList,
  hasPlace,
  hopsText,
  isStale,
  NODE_FILTERS,
  NODE_SORTS,
  signalBars,
  sortNodes,
  type NodeFilterId,
  type NodeSortId,
} from '../nodeList';
import {
  Banner,
  EmptyState,
  PageHeader,
  PageSkeleton,
  Section,
  SectionGroup,
  Sparkline,
  StatTile,
  type Tone,
} from '../ui';

const NeighborsMiniMap = lazy(() =>
  import('../../components/NeighborsMiniMap').then((m) => ({ default: m.NeighborsMiniMap }))
);

const PAGE_SIZE = 100;

/** 1.0 helper kept for callers and tests: type chips by id, plus search. */
export function filterNodes(nodes: DirectoryNode[], query: string, typeFilter: string) {
  return filterNodeList(nodes, query, typeFilter);
}

const QUALITY_TONE: Record<string, Tone> = {
  good: 'ok',
  fair: 'warn',
  poor: 'off',
  unknown: 'off',
};

/** Kept while the app is open so coming back from a node lands where you were. */
interface ListState {
  query: string;
  filter: NodeFilterId;
  sort: NodeSortId;
  limit: number;
  scrollTop: number;
}
let savedList: ListState = {
  query: '',
  filter: 'all',
  sort: 'last_heard',
  limit: PAGE_SIZE,
  scrollTop: 0,
};

/** Test hook: forget the remembered list position. */
export function resetNodeListState() {
  savedList = { query: '', filter: 'all', sort: 'last_heard', limit: PAGE_SIZE, scrollTop: 0 };
}

function scrollParent(el: HTMLElement | null): HTMLElement | null {
  let cur = el?.parentElement ?? null;
  while (cur) {
    const style = window.getComputedStyle(cur);
    if (/(auto|scroll)/.test(style.overflowY) && cur.scrollHeight > cur.clientHeight) return cur;
    cur = cur.parentElement;
  }
  return (document.scrollingElement as HTMLElement | null) ?? null;
}

export function SignalMeter({ snr }: { snr: number | null | undefined }) {
  const bars = signalBars(snr);
  const color = QUALITY_COLORS[snrQuality(snr ?? null)];
  return (
    <span className="inline-flex items-center gap-2" data-testid="othex-signal">
      <span aria-hidden="true" className="inline-flex h-3 items-end gap-0.5">
        {[1, 2, 3, 4].map((b) => (
          <span
            key={b}
            className="w-1 rounded-sm"
            style={{
              height: `${b * 25}%`,
              background: b <= bars ? color : 'hsl(var(--surface-3))',
            }}
          />
        ))}
      </span>
      <span className="tabular-nums" style={{ color: snr == null ? undefined : color }}>
        {snr == null ? '—' : `${snr.toFixed(1)} dB`}
      </span>
    </span>
  );
}

function NodeDirectory() {
  const shell = useOthexShellContext();
  const { distanceUnit } = useDistanceUnit();
  const [query, setQuery] = useState(savedList.query);
  const [filter, setFilter] = useState<NodeFilterId>(savedList.filter);
  const [sort, setSort] = useState<NodeSortId>(savedList.sort);
  const [limit, setLimit] = useState(savedList.limit);
  const rootRef = useRef<HTMLDivElement>(null);
  const restored = useRef(false);
  const nodes = useOthexData((signal) => othexApi.nodes(30, signal), [], 60_000);
  const meta = useOthexData((signal) => othexApi.nodeMeta(signal), []);
  const favorites = useMemo(() => favoriteSet(meta.data), [meta.data]);
  const config = shell?.statusProps.config ?? null;
  const here = config && hasPlace(config) ? { lat: config.lat, lon: config.lon } : null;
  const all = useMemo(() => nodes.data ?? [], [nodes.data]);
  const counts = useMemo(() => filterCounts(all, query, favorites), [all, query, favorites]);
  const shown = useMemo(
    () => sortNodes(filterNodeList(all, query, filter, favorites), sort, here),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [all, query, filter, favorites, sort, here?.lat, here?.lon]
  );
  const nowSec = Date.now() / 1000;

  // Remember filters and scroll position for the way back from a node.
  const stateRef = useRef({ query, filter, sort, limit });
  stateRef.current = { query, filter, sort, limit };
  useEffect(() => {
    const root = rootRef.current;
    return () => {
      const sp = scrollParent(root);
      savedList = { ...stateRef.current, scrollTop: sp?.scrollTop ?? 0 };
    };
  }, []);
  useLayoutEffect(() => {
    if (restored.current || !nodes.data) return;
    restored.current = true;
    if (savedList.scrollTop > 0) {
      const sp = scrollParent(rootRef.current);
      if (sp) sp.scrollTop = savedList.scrollTop;
    }
  }, [nodes.data]);

  // The directory lists every stored contact; only some were heard lately.
  const heard30 = all.filter(
    (n) => n.last_heard != null && nowSec - n.last_heard <= 30 * 86400
  ).length;
  const summary = nodes.data
    ? `${all.length} known node${all.length === 1 ? '' : 's'} · ${heard30} heard in 30 days${favorites.size ? ` · ${favorites.size} favorite${favorites.size === 1 ? '' : 's'}` : ''}`
    : nodes.error
      ? 'Unavailable right now'
      : 'Loading';

  return (
    <div
      ref={rootRef}
      className="mx-auto max-w-5xl space-y-3 p-4 md:p-6"
      data-testid="othex-nodes-page"
    >
      <PageHeader title="Nodes" summary={summary} />
      {nodes.error && (
        <Banner tone="warn" action={{ label: 'Retry', onClick: nodes.retry }}>
          {nodes.data
            ? 'Could not refresh the list; showing the last one.'
            : 'Could not load the nodes.'}{' '}
          {nodes.error}
        </Banner>
      )}

      <div className="sticky top-0 z-10 -mx-4 space-y-2 bg-background px-4 pb-2 pt-1 md:-mx-6 md:px-6">
        <div className="relative">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setLimit(PAGE_SIZE);
            }}
            placeholder="Search by name or key"
            aria-label="Search nodes"
            className="h-11 pl-9"
          />
        </div>
        <div className="flex flex-col gap-2 md:flex-row md:items-center">
          <div
            className="-mx-1 flex min-w-0 flex-1 gap-2 overflow-x-auto px-1 pb-1 [scrollbar-width:none]"
            role="group"
            aria-label="Show"
          >
            {NODE_FILTERS.map((f) => {
              const on = filter === f.id;
              return (
                <button
                  key={f.id}
                  type="button"
                  aria-pressed={on}
                  onClick={() => {
                    setFilter(f.id);
                    setLimit(PAGE_SIZE);
                  }}
                  className={cn(
                    'inline-flex min-h-11 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-4 text-sm',
                    on
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-surface-2 text-muted-foreground hover:bg-surface-3'
                  )}
                >
                  {f.label}
                  <span className={cn('tabular-nums', on ? 'opacity-80' : 'text-faint')}>
                    {counts[f.id]}
                  </span>
                </button>
              );
            })}
          </div>
          <label className="flex shrink-0 items-center gap-2 text-sm text-muted-foreground">
            <span className="md:sr-only">Sort by</span>
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as NodeSortId)}
              className="h-11 rounded-full bg-surface-2 px-3 text-sm text-foreground"
            >
              {NODE_SORTS.map((s) => (
                <option key={s.id} value={s.id} disabled={s.id === 'distance' && !here}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {!nodes.data && nodes.loading && (
        <PageSkeleton rows={8} header={false} label="Loading nodes" />
      )}

      {nodes.data && (
        <>
          <div className="hidden grid-cols-[minmax(0,2fr)_6rem_7rem_5rem_6rem_7rem] gap-3 px-3 text-xs text-muted-foreground md:grid">
            <span>Name</span>
            <span>Type</span>
            <span>Last heard</span>
            <span>Hops</span>
            <span>Distance</span>
            <span>Signal</span>
          </div>
          <ul className="space-y-1" aria-label="Nodes">
            {shown.slice(0, limit).map((n) => {
              const key = n.public_key ?? '';
              const fav = favorites.has(key.toLowerCase());
              const stale = isStale(n.last_heard, nowSec);
              const km = distanceKm(here, n);
              return (
                <li key={key}>
                  <button
                    type="button"
                    onClick={() => key && openNodePage(key)}
                    data-stale={stale ? 'true' : undefined}
                    className="grid min-h-11 w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-0.5 rounded-othex bg-card px-3 py-2 text-left hover:bg-accent md:grid-cols-[minmax(0,2fr)_6rem_7rem_5rem_6rem_7rem]"
                  >
                    <span
                      className={cn(
                        'flex min-w-0 items-center gap-1.5',
                        stale ? 'text-muted-foreground' : 'text-foreground'
                      )}
                    >
                      {fav && (
                        <Star
                          className="h-3.5 w-3.5 shrink-0 fill-current text-accent-teal"
                          aria-label="Favorite"
                        />
                      )}
                      <span className="truncate">{n.name || shortKey(n.public_key, 12)}</span>
                      <span className="shrink-0 font-mono text-xs text-faint">
                        {shortKey(n.public_key, 4)}
                      </span>
                      {stale && <span className="shrink-0 text-xs text-faint">stale</span>}
                    </span>
                    <span className="justify-self-end text-sm md:order-last md:justify-self-start">
                      <SignalMeter snr={n.snr} />
                    </span>
                    <span className="col-span-2 truncate text-xs text-muted-foreground md:hidden">
                      {nodeTypeLabel(n.type)} · {timeAgo(n.last_heard)} · {hopsText(n.hops)}
                      {km != null && <> · {formatDistance(km, distanceUnit)}</>}
                    </span>
                    <span className="hidden text-sm text-muted-foreground md:block">
                      {nodeTypeLabel(n.type)}
                    </span>
                    <span className="hidden text-sm text-muted-foreground md:block">
                      {timeAgo(n.last_heard)}
                    </span>
                    <span className="hidden text-sm text-muted-foreground md:block">
                      {hopsText(n.hops)}
                    </span>
                    <span className="hidden text-sm text-muted-foreground md:block">
                      {km == null ? '—' : formatDistance(km, distanceUnit)}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          {shown.length > limit && (
            <Button
              variant="secondary"
              className="min-h-11 w-full font-normal"
              onClick={() => setLimit((l) => l + PAGE_SIZE)}
            >
              Show more ({shown.length - limit} left)
            </Button>
          )}
          {shown.length === 0 && (
            <EmptyState
              text={
                filter === 'favorites' && !query
                  ? 'No favorites yet. Star a node from its page.'
                  : 'No nodes match.'
              }
              action={
                query || filter !== 'all' ? (
                  <Button
                    className="min-h-11 font-normal"
                    onClick={() => {
                      setQuery('');
                      setFilter('all');
                    }}
                  >
                    Show all nodes
                  </Button>
                ) : undefined
              }
            />
          )}
        </>
      )}
    </div>
  );
}

function LinkList({ title, links, empty }: { title: string; links: NodeLink[]; empty: string }) {
  const max = Math.max(1, ...links.map((l) => l.count));
  return (
    <div className="space-y-1">
      <h3 className="text-sm font-normal text-foreground">
        {title} <span className="text-muted-foreground">({links.length})</span>
      </h3>
      {links.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="space-y-1 text-sm text-muted-foreground">
          {links.map((l) => (
            <li key={l.public_key} className="space-y-0.5">
              <div className="flex flex-wrap items-center gap-x-2">
                <button
                  type="button"
                  className="min-h-11 text-left text-primary underline-offset-2 hover:underline"
                  onClick={() => openNodePage(l.public_key)}
                >
                  {l.name ?? shortKey(l.public_key, 12)}
                </button>
                <span className="tabular-nums">{l.count}×</span>
                <span>{timeAgo(l.last_heard)}</span>
                {l.snr != null && (
                  <span style={{ color: QUALITY_COLORS[l.quality] }}>
                    SNR {l.snr.toFixed(1)} dB
                  </span>
                )}
              </div>
              <div aria-hidden="true" className="h-1.5 rounded-full bg-surface-2">
                <div
                  className="h-1.5 rounded-full"
                  style={{
                    width: `${Math.max(4, (l.count / max) * 100)}%`,
                    background: QUALITY_COLORS[l.quality],
                  }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function CopyField({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 select-all break-all rounded-othex bg-surface-2 p-2 text-xs text-foreground">
          {value}
        </code>
        <Button
          variant="secondary"
          className="min-h-11 shrink-0 font-normal"
          onClick={async () => {
            setCopied(await copyText(value));
            window.setTimeout(() => setCopied(false), 1500);
          }}
          aria-label={`Copy ${label.toLowerCase()}`}
        >
          <Copy className="mr-2 h-4 w-4" aria-hidden="true" />
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
    </div>
  );
}

function formatField(key: string, value: unknown): string {
  if (value == null || value === '') return '—';
  if (
    typeof value === 'number' &&
    /(_at|_seen|_advert|_contacted|last_seen|first_seen)$/.test(key)
  ) {
    if (value > 1_000_000_000)
      return `${new Date(value * 1000).toLocaleString()} (${timeAgo(value)})`;
  }
  if (key === 'type' && typeof value === 'number') return `${value} (${nodeTypeLabel(value)})`;
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function NoteEditor({
  publicKey,
  saved,
  loadError,
  onRetry,
  draft,
  onDraft,
  onSaved,
}: {
  publicKey: string;
  /** The saved note; null while it is not known yet (loading or failed). */
  saved: string | null;
  loadError: string | null;
  onRetry: () => void;
  /** Unsaved text, kept by the node page so closing the section keeps it. */
  draft: string | null;
  onDraft: (text: string | null) => void;
  onSaved: (m: NodeMeta) => void;
}) {
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | string>('idle');
  const known = saved !== null;
  const text = draft ?? saved ?? '';
  const latest = useRef(text);
  latest.current = text;
  if (!known) {
    return loadError ? (
      <Banner tone="warn" action={{ label: 'Retry', onClick: onRetry }}>
        Your note could not be loaded ({loadError}), so it cannot be edited yet.
      </Banner>
    ) : (
      <p className="text-sm text-muted-foreground" role="status">
        Loading your note
      </p>
    );
  }
  return (
    <form
      className="space-y-2"
      onSubmit={async (e) => {
        e.preventDefault();
        const submitted = text;
        setState('saving');
        try {
          const result = await othexApi.saveNodeMeta(publicKey, { note: submitted });
          onSaved(result);
          // Typing went on while saving: keep the newer text as the draft.
          if (latest.current === submitted) {
            onDraft(null);
            setState('saved');
          } else {
            setState('idle');
          }
        } catch (err) {
          setState(err instanceof Error ? err.message : 'Could not save.');
        }
      }}
    >
      <label className="block text-sm text-muted-foreground" htmlFor={`note-${publicKey}`}>
        Only you see this. It stays on the server and is never sent on air.
      </label>
      <textarea
        id={`note-${publicKey}`}
        value={text}
        maxLength={NODE_NOTE_MAX}
        rows={3}
        onChange={(e) => {
          onDraft(e.target.value === saved ? null : e.target.value);
          setState('idle');
        }}
        className="w-full rounded-othex bg-surface-2 p-3 text-sm text-foreground"
        placeholder="e.g. On the water tower, owner is a friend"
      />
      <div className="flex items-center gap-3">
        <Button
          type="submit"
          className="min-h-11 font-normal"
          disabled={state === 'saving' || text === saved}
        >
          Save note
        </Button>
        <span className="text-xs text-muted-foreground" role="status">
          {state === 'saving'
            ? 'Saving'
            : state === 'saved'
              ? 'Saved'
              : state !== 'idle'
                ? state
                : `${text.length}/${NODE_NOTE_MAX}`}
        </span>
      </div>
    </form>
  );
}

function advertChain(p: AdvertPath, node: HopChainNode, me: HopChainNode): HopChainNode[] {
  const chain = hopChainFromPath(
    {
      path: p.path_hex,
      path_len: p.path_len,
      heard_count: p.heard_count,
      first_heard: p.first_seen,
      last_heard: p.last_seen,
      snr: null,
      rssi: null,
      best_snr: null,
      hops: p.hops,
      to_receiver_km: null,
      total_km: null,
      complete: true,
    },
    {
      public_key: node.publicKey ?? null,
      name: node.name ?? null,
      type: null,
      lat: null,
      lon: null,
      last_heard: null,
    },
    {
      public_key: me.publicKey ?? null,
      name: me.name ?? null,
      type: null,
      lat: null,
      lon: null,
      last_heard: null,
    }
  );
  return chain;
}

function NodeDetailView({ publicKey }: { publicKey: string }) {
  const shell = useOthexShellContext();
  const { distanceUnit } = useDistanceUnit();
  const wanted = publicKey.toLowerCase();
  const detail = useOthexData<NodeDetail>(
    (signal) => othexApi.node(publicKey, signal),
    [publicKey],
    60_000,
    {
      key: wanted,
    }
  );
  const history = useOthexData<SignalHistory>(
    (signal) => othexApi.signalHistory(publicKey, 7, signal),
    [publicKey],
    120_000,
    { key: wanted }
  );
  const metaList = useOthexData((signal) => othexApi.nodeMeta(signal), [], undefined, {
    key: wanted,
  });
  const [metaOverride, setMetaOverride] = useState<NodeMeta | null>(null);
  // Othex: the unsaved note lives here so closing its section keeps it.
  const [noteDraft, setNoteDraft] = useState<{ key: string; text: string } | null>(null);
  const [showKey, setShowKey] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<{
    key: string;
    text: string;
    chain?: HopChainNode[];
  } | null>(null);

  const contactKey = detail.data?.contact.public_key?.toLowerCase();
  // Actions only once the loaded node is the one asked for.
  const identityOk = contactKey === wanted;
  const meta =
    metaOverride && metaOverride.public_key === wanted
      ? metaOverride
      : (metaList.data?.find((m) => m.public_key.toLowerCase() === wanted) ?? null);
  // Unknown (loading or failed) is not the same as "no note": editing waits.
  const metaKnown = (metaOverride && metaOverride.public_key === wanted) || metaList.data != null;
  const savedNote = metaKnown ? (meta?.note ?? '') : null;

  if (!detail.data) {
    if (detail.loading || !detail.error) {
      return (
        <div className="mx-auto max-w-5xl p-4 md:p-6">
          <PageSkeleton rows={6} label="Loading node" />
        </div>
      );
    }
    return (
      <div className="mx-auto max-w-5xl space-y-3 p-4 md:p-6" data-testid="othex-node-detail">
        <Banner tone="warn" action={{ label: 'Retry', onClick: detail.retry }}>
          This node could not be loaded ({detail.error}).
        </Banner>
        <Button
          variant="secondary"
          className="min-h-11 font-normal"
          onClick={() => openOthexPage({ page: 'nodes' })}
        >
          Back to nodes
        </Button>
      </div>
    );
  }

  const { contact, advert_paths, heard_by, hears } = detail.data;
  const hasPos = hasPlace(contact);
  const name = contact.name || shortKey(contact.public_key, 12);
  const share = shareString(contact.public_key, contact.type, contact.name);
  const lastHeard = (contact.last_seen ?? contact.last_advert) as number | null;
  const stale = isStale(lastHeard);
  const neighbors = [...heard_by, ...hears]
    .filter((l) => l.lat != null && l.lon != null && l.snr != null)
    .map((l) => ({
      lat: l.lat ?? null,
      lon: l.lon ?? null,
      name: l.name ?? null,
      pubkey_prefix: l.public_key.slice(0, 12),
      snr: l.snr as number,
    }));
  const isRepeater = contact.type === 2;
  const canOpen = contact.type === 1 || contact.type === 2 || contact.type === 3;
  const fields = Object.entries(contact).filter(([k]) => showKey || k !== 'public_key');
  const config = shell?.statusProps.config ?? null;
  const meNode: HopChainNode = {
    publicKey: config?.public_key ?? null,
    name: config?.name ?? 'This radio',
  };
  const thisNode: HopChainNode = { publicKey: contact.public_key, name };
  const here = config && hasPlace(config) ? config : null;
  const km = distanceKm(here, contact);

  const hist = history.data;
  const snrValues = (hist?.points ?? []).map((p) => p.snr).filter((v): v is number => v != null);
  const lastSnr = snrValues.length
    ? snrValues[snrValues.length - 1]
    : (heard_by.find((l) => l.snr != null)?.snr ?? null);
  const signalTone = QUALITY_TONE[snrQuality(lastSnr)];
  const latestPath = [...advert_paths].sort((a, b) => b.last_seen - a.last_seen)[0];
  const shortest = advert_paths.length ? Math.min(...advert_paths.map((p) => p.path_len)) : null;
  const battery = typeof contact.battery_mv === 'number' ? (contact.battery_mv as number) : null;
  const shownResult = result && result.key === wanted ? result : null;

  const toggleFavorite = async () => {
    setBusy('favorite');
    try {
      setMetaOverride(
        await othexApi.saveNodeMeta(contact.public_key, { favorite: !meta?.favorite })
      );
    } catch (err) {
      setResult({ key: wanted, text: err instanceof Error ? err.message : 'Could not save.' });
    } finally {
      setBusy(null);
    }
  };

  const runOnAir = async (
    kind: 'trace' | 'discover',
    req: { title: string; sends: string; confirmLabel: string },
    send: () => Promise<{ text: string; chain?: HopChainNode[] }>
  ) => {
    if (!identityOk) return;
    if (!(await confirmRadioAction(req))) {
      setResult({ key: wanted, text: NOT_SENT_MESSAGE });
      return;
    }
    setBusy(kind);
    setResult(null);
    try {
      const r = await send();
      setResult({ key: wanted, ...r });
    } catch (err) {
      setResult({ key: wanted, text: err instanceof Error ? err.message : 'That did not work.' });
    } finally {
      setBusy(null);
    }
  };

  const openConversation = () =>
    shell &&
    navigateOthex('chats', {
      ...shell,
      activeConversation: { type: 'contact', id: contact.public_key, name },
    });

  return (
    <div
      className="mx-auto max-w-5xl space-y-4 p-4 md:p-6"
      data-testid="othex-node-detail"
      data-node-key={contactKey}
    >
      <div className="space-y-1">
        <Button
          variant="ghost"
          className="-ml-3 min-h-11 font-normal text-muted-foreground"
          onClick={() => openOthexPage({ page: 'nodes' })}
        >
          <ArrowLeft className="mr-2 h-4 w-4" aria-hidden="true" /> All nodes
        </Button>
        <PageHeader
          title={name}
          summary={`${nodeTypeLabel(contact.type)}${stale ? ' · not heard in 7 days' : ''}${meta?.note ? ` · ${meta.note}` : ''}`}
          actions={
            <button
              type="button"
              aria-pressed={Boolean(meta?.favorite)}
              aria-label={meta?.favorite ? 'Remove from favorites' : 'Add to favorites'}
              disabled={!identityOk || busy === 'favorite'}
              onClick={toggleFavorite}
              className="inline-flex h-11 w-11 items-center justify-center rounded-full bg-surface-2 text-muted-foreground hover:bg-surface-3 disabled:opacity-50"
            >
              <Star
                className={cn('h-5 w-5', meta?.favorite && 'fill-current text-accent-teal')}
                aria-hidden="true"
              />
            </button>
          }
        />
      </div>

      <div className="grid grid-cols-2 gap-2 md:grid-cols-4" data-testid="othex-node-tiles">
        <StatTile
          label="Last heard"
          value={timeAgo(lastHeard)}
          tone={stale ? 'off' : 'ok'}
          hint={lastHeard ? new Date(lastHeard * 1000).toLocaleDateString() : 'Never'}
        />
        <StatTile
          label="Signal"
          value={lastSnr == null ? '—' : `${lastSnr.toFixed(1)} dB`}
          tone={signalTone}
          sparkline={
            snrValues.length > 1 ? (
              <Sparkline values={snrValues} tone={signalTone} label="SNR over the last 7 days" />
            ) : undefined
          }
          hint={
            hist
              ? hist.count
                ? `${hist.count} reading${hist.count === 1 ? '' : 's'} in 7 days${hist.truncated ? ' (latest shown)' : ''}`
                : 'No direct readings in 7 days'
              : history.error
                ? 'History unavailable'
                : 'Loading history'
          }
        />
        <StatTile
          label="Hops"
          value={hopsText(shortest)}
          hint={
            latestPath
              ? `latest advert ${hopsText(latestPath.path_len).toLowerCase()}`
              : 'No adverts heard'
          }
        />
        {battery != null ? (
          <StatTile label="Battery" value={`${(battery / 1000).toFixed(2)} V`} />
        ) : (
          <StatTile
            label="Distance"
            value={km == null ? '—' : formatDistance(km, distanceUnit)}
            hint={
              km == null
                ? hasPos
                  ? 'Set this radio’s location'
                  : 'No location shared'
                : 'from this radio'
            }
          />
        )}
      </div>

      <div className="flex flex-wrap gap-2" aria-label="Actions" role="group">
        {hasPos && (
          <Button
            className="min-h-11 font-normal"
            disabled={!identityOk}
            onClick={() => openMapFocus(contact.public_key)}
          >
            <MapPin className="mr-2 h-4 w-4" aria-hidden="true" /> Show on map
          </Button>
        )}
        {canOpen && shell && (
          <Button
            variant="secondary"
            className="min-h-11 font-normal"
            disabled={!identityOk}
            onClick={openConversation}
          >
            {isRepeater ? (
              <TerminalSquare className="mr-2 h-4 w-4" aria-hidden="true" />
            ) : (
              <MessageSquare className="mr-2 h-4 w-4" aria-hidden="true" />
            )}
            {isRepeater ? 'Open repeater' : 'Open chat'}
          </Button>
        )}
        <Button
          variant="secondary"
          className="min-h-11 font-normal"
          disabled={!identityOk || busy != null}
          onClick={() =>
            runOnAir(
              'trace',
              {
                title: `Trace ${name}?`,
                sends: `This sends a trace packet along the known route to ${name} and waits for its signal report.`,
                confirmLabel: 'Send trace',
              },
              async () => {
                const r = await api.requestTrace(contact.public_key);
                return {
                  text: `Trace back over ${hopsText(r.path_len).toLowerCase()}. They heard us at ${fmt(
                    r.remote_snr,
                    'dB',
                    1
                  )}, we heard them at ${fmt(r.local_snr, 'dB', 1)}.`,
                };
              }
            )
          }
        >
          <Route className="mr-2 h-4 w-4" aria-hidden="true" />{' '}
          {busy === 'trace' ? 'Tracing' : 'Trace'}
        </Button>
        <Button
          variant="secondary"
          className="min-h-11 font-normal"
          disabled={!identityOk || busy != null}
          onClick={() =>
            runOnAir(
              'discover',
              {
                title: `Find a path to ${name}?`,
                sends: `This floods a path-discovery request to ${name} and stores the route it reports back.`,
                confirmLabel: 'Find path',
              },
              async () => {
                const r = await api.requestPathDiscovery(contact.public_key);
                const hops = parsePathHops(r.forward_path.path, r.forward_path.path_len);
                const back = parsePathHops(r.return_path.path, r.return_path.path_len);
                return {
                  text: `Path found: ${hopsText(hops.length).toLowerCase()} out, ${hopsText(back.length).toLowerCase()} back.`,
                  chain: [
                    { ...meNode, role: 'start' },
                    ...hops.map((h, i) => ({
                      id: `d-${i}`,
                      prefix: h,
                      name: h.toUpperCase(),
                      role: 'hop' as const,
                    })),
                    { ...thisNode, role: 'end' },
                  ],
                };
              }
            )
          }
        >
          <Radar className="mr-2 h-4 w-4" aria-hidden="true" />{' '}
          {busy === 'discover' ? 'Finding' : 'Discover path'}
        </Button>
      </div>
      <a
        href={analyzerNodeUrl(contact.public_key)}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex min-h-11 items-center gap-1.5 text-sm text-muted-foreground underline-offset-2 hover:underline"
      >
        See this node on the wider mesh analyzer
        <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
      </a>
      {shownResult && (
        <div
          className="space-y-2 rounded-othex bg-surface-1 p-3 text-sm text-muted-foreground"
          role="status"
        >
          <p>{shownResult.text}</p>
          {shownResult.chain && (
            <HopChain
              nodes={shownResult.chain}
              label={`Path to ${name}`}
              onOpenNode={openNodePage}
            />
          )}
        </div>
      )}
      {detail.error && (
        <Banner tone="warn" action={{ label: 'Retry', onClick: detail.retry }}>
          Could not refresh; showing what was loaded{' '}
          {timeAgo(detail.updatedAt ? detail.updatedAt / 1000 : null)}.
        </Banner>
      )}

      <SectionGroup defaultOpenId={hasPos ? 'location' : 'links'}>
        {hasPos && (
          <Section
            id="location"
            title="Location"
            summary={`${contact.lat!.toFixed(5)}, ${contact.lon!.toFixed(5)}${km != null ? ` · ${formatDistance(km, distanceUnit)} away` : ''}`}
          >
            <div className="flex h-64 overflow-hidden rounded-othex [[data-theme=othex]_&_.leaflet-tile-pane]:[filter:invert(1)_hue-rotate(180deg)_brightness(0.8)_contrast(0.85)_saturate(0.5)]">
              <Suspense fallback={<PageSkeleton rows={3} header={false} label="Loading map" />}>
                <NeighborsMiniMap
                  neighbors={neighbors}
                  radioLat={contact.lat}
                  radioLon={contact.lon}
                  radioName={name}
                />
              </Suspense>
            </div>
          </Section>
        )}

        <Section
          id="links"
          title="Links"
          summary={`Heard by ${heard_by.length} · hears ${hears.length} · last 30 days`}
        >
          <div className="grid gap-4 md:grid-cols-2">
            <LinkList title="Heard by" links={heard_by} empty="Nobody has relayed this node yet." />
            <LinkList title="Hears" links={hears} empty="No nodes heard through this one yet." />
          </div>
        </Section>

        <Section
          id="paths"
          title="Path history"
          summary={
            advert_paths.length
              ? `${advert_paths.length} route${advert_paths.length === 1 ? '' : 's'} its adverts took to this radio`
              : 'No advert paths recorded'
          }
        >
          {advert_paths.length === 0 ? (
            <p className="text-sm text-muted-foreground">No advert paths recorded.</p>
          ) : (
            <ul className="space-y-2">
              {advert_paths.map((p) => (
                <li
                  key={`${p.path_hex}-${p.path_len}`}
                  className="space-y-1 rounded-othex bg-surface-1 p-3 text-sm"
                >
                  <div className="text-foreground">
                    {hopsText(p.path_len)}
                    <span className="text-muted-foreground">
                      {' '}
                      · heard {p.heard_count}× · last {timeAgo(p.last_seen)}
                    </span>
                  </div>
                  <HopChain
                    nodes={advertChain(p, thisNode, meNode)}
                    label={`Advert route ${hopsText(p.path_len).toLowerCase()}`}
                    onOpenNode={openNodePage}
                  />
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section
          id="note"
          title="Private note"
          summary={
            noteDraft?.key === wanted
              ? 'Unsaved changes'
              : meta?.note
                ? meta.note
                : metaKnown
                  ? 'None yet'
                  : metaList.error
                    ? 'Could not load'
                    : 'Loading'
          }
        >
          <NoteEditor
            publicKey={contact.public_key}
            saved={savedNote}
            loadError={metaList.error}
            onRetry={metaList.retry}
            draft={noteDraft?.key === wanted ? noteDraft.text : null}
            onDraft={(text) => setNoteDraft(text === null ? null : { key: wanted, text })}
            onSaved={setMetaOverride}
          />
        </Section>

        <Section id="share" title="Share" summary="Public key and share string">
          <div className="space-y-3">
            <CopyField label="Public key" value={contact.public_key.toUpperCase()} />
            <CopyField label="Share string" value={share} />
          </div>
        </Section>

        <Section
          id="fields"
          title="All fields"
          summary={`${fields.length} fields from the node list`}
        >
          <dl className="grid grid-cols-1 gap-x-4 gap-y-2 text-sm sm:grid-cols-[12rem_minmax(0,1fr)]">
            {fields.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-muted-foreground">{k.replace(/_/g, ' ')}</dt>
                <dd
                  className={cn(
                    'break-all text-foreground',
                    k.includes('path') && 'font-mono text-xs'
                  )}
                >
                  {formatField(k, v)}
                </dd>
              </div>
            ))}
          </dl>
          {!showKey && (
            <Button
              variant="ghost"
              className="min-h-11 font-normal"
              onClick={() => setShowKey(true)}
            >
              Show key too
            </Button>
          )}
        </Section>
      </SectionGroup>
    </div>
  );
}

export default function NodesPage({ arg }: { arg?: string }) {
  if (arg) return <NodeDetailView key={arg.toLowerCase()} publicKey={arg} />;
  return <NodeDirectory />;
}
