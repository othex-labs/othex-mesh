import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Bot } from 'lucide-react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { cn } from '@/lib/utils';

import {
  Banner,
  FieldRow,
  ListEditor,
  PageHeader,
  PageSkeleton,
  Section,
  SectionGroup,
  Sparkline,
  StatTile,
  SwitchRow,
  ToneDot,
  type Tone,
} from '../ui';
import {
  botApi,
  friendlyError,
  isConflict,
  type BotLimits,
  type BotSettings,
  type BotStatus,
  type CommandInfo,
  type CommandsResponse,
  type ConflictField,
  type MeshChannel,
  type MeshContact,
  type TotalsResponse,
} from '../bot/api';
import { ActivityPanel, DailyTotals } from '../bot/ActivityPanel';
import { ConflictDialog } from '../bot/ConflictDialog';
import { ContactPicker } from '../bot/ContactPicker';
import { JumpNav, scrollToSection, type JumpItem } from '../bot/JumpNav';
import { PrivateChannelRadio, PrivateChannelSheet } from '../bot/PrivateChannel';
import {
  botChecklist,
  browserTimeZone,
  clockText,
  inText,
  atPath,
  channelId,
  keysDirty,
  quietSummary,
  rebaseDraft,
  rebaseEdit,
  commandsOn,
  savedSummary,
  utf8Bytes,
  withPath,
  type CheckItem,
  type Edit,
} from '../bot/state';
import { TestPanel, type ChannelChoice } from '../bot/TestPanel';

const TOTALS_POLL_MS = 30_000;
const SAVED_NOTE_MS = 2500;

type SectionId = 'rules' | 'access' | 'limits' | 'quiet' | 'llm' | 'test' | 'activity';

export const JUMPS: (JumpItem & { id: SectionId })[] = [
  { id: 'rules', label: 'Rules' },
  { id: 'access', label: 'Access' },
  { id: 'limits', label: 'Limits' },
  { id: 'quiet', label: 'Quiet hours' },
  { id: 'llm', label: 'LLM' },
  { id: 'test', label: 'Test' },
  { id: 'activity', label: 'Activity' },
];

/** Settings each section saves with its Save button (switches save at once). */
const SECTION_KEYS: Partial<Record<SectionId, (keyof BotSettings)[]>> = {
  rules: ['channels', 'onboarding', 'label'],
  limits: ['limits', 'max_age_seconds'],
  quiet: ['quiet', 'timezone'],
  llm: ['llm'],
};

const LIMIT_FIELDS: { key: keyof BotLimits; label: string; hint: string; step?: number }[] = [
  { key: 'global_seconds', label: 'Global gap (seconds)', hint: 'Time between any two replies.' },
  {
    key: 'per_user_seconds',
    label: 'Per person (seconds)',
    hint: 'Time before the same person gets another reply.',
  },
  {
    key: 'per_channel_seconds',
    label: 'Per channel (seconds)',
    hint: 'Default gap on each channel. A channel can set its own.',
  },
  {
    key: 'tx_spacing_seconds',
    label: 'Send spacing (seconds)',
    hint: 'Gap between the parts of one reply.',
    step: 0.1,
  },
  {
    key: 'tx_delay_ms',
    label: 'Send delay (ms)',
    hint: 'Short pause before each part, so the mesh settles.',
  },
  {
    key: 'cooldown_queue_seconds',
    label: 'Wait in line (seconds)',
    hint: 'If a gap (global or per channel) ends within this time, wait and reply instead of skipping.',
  },
  {
    key: 'llm_user_daily',
    label: 'LLM answers per person a day',
    hint: 'How many ask answers one person can get each day.',
  },
  {
    key: 'llm_global_daily',
    label: 'LLM answers a day in total',
    hint: 'ask answers for everyone together each day.',
  },
];

const inputClass =
  'min-h-[44px] w-full rounded-[10px] bg-muted px-3 py-2 text-base text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:text-sm';

function isObj(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/** Merge a settings patch into a draft (objects field by field; channels whole). */
function withPatch(d: BotSettings, patch: Partial<BotSettings>): BotSettings {
  const out: Record<string, unknown> = { ...d };
  for (const [k, v] of Object.entries(patch)) {
    const cur = out[k];
    out[k] = isObj(cur) && isObj(v) && k !== 'channels' ? { ...cur, ...v } : v;
  }
  return out as unknown as BotSettings;
}

function pick<T extends object>(obj: T, keys: string[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const k of keys) out[k] = (obj as Record<string, unknown>)[k];
  return out;
}

function NumberInput({
  id,
  value,
  onChange,
  step,
  min = 0,
  max,
  allowEmpty,
  placeholder,
}: {
  id: string;
  value: number | null;
  onChange: (next: number | null) => void;
  step?: number;
  min?: number;
  max?: number;
  allowEmpty?: boolean;
  placeholder?: string;
}) {
  return (
    <input
      id={id}
      type="number"
      inputMode="decimal"
      min={min}
      max={max}
      step={step ?? 1}
      placeholder={placeholder}
      value={value === null ? '' : String(value)}
      onChange={(e) => {
        const raw = e.target.value;
        if (raw === '') onChange(allowEmpty ? null : 0);
        else if (!Number.isNaN(Number(raw))) onChange(Number(raw));
      }}
      className={inputClass}
    />
  );
}

function SubHead({ children }: { children: ReactNode }) {
  return <h3 className="pb-1 pt-4 text-sm text-muted-foreground first:pt-1">{children}</h3>;
}

/** The small Save row at the end of a section with typed fields. */
function SaveRow({
  dirty,
  busy,
  note,
  error,
  onSave,
  onDiscard,
  canSave,
}: {
  dirty: boolean;
  busy: boolean;
  note: boolean;
  error: string | null;
  onSave: () => void;
  onDiscard: () => void;
  /** Save can be pressed (default: when dirty). */
  canSave?: boolean;
}) {
  return (
    <div className="flex flex-col gap-1 pt-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          className="min-h-[44px] font-normal"
          disabled={!(canSave ?? dirty) || busy}
          onClick={onSave}
        >
          Save
        </Button>
        {dirty ? (
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal"
            disabled={busy}
            onClick={onDiscard}
          >
            Undo changes
          </Button>
        ) : null}
        {note ? (
          <span className="text-xs text-muted-foreground" role="status">
            Saved
          </span>
        ) : dirty ? (
          <span className="text-xs text-muted-foreground">Not saved yet</span>
        ) : null}
      </div>
      {error ? (
        <p role="alert" className="text-xs text-muted-foreground">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function checkTone(item: CheckItem): Tone {
  if (item.ok) return 'ok';
  return item.blocks === 'all' ? 'off' : 'warn';
}

/** One settings save: built when its turn in the queue comes (see `send`). */
interface Built {
  body: Record<string, unknown>;
  /** Saved values the change was made on (sent as `_base`). */
  base: Record<string, unknown>;
}

interface ConflictState {
  fields: ConflictField[];
  /** Keep mine: send the user's values again over what is saved now. */
  keepMine: () => Promise<unknown>;
}

type BotEdit = Edit<BotSettings>;

/**
 * Unsaved edits left behind when the page is changed inside the app; they
 * come back (carried onto the newest saved settings) when the page opens
 * again, until saved or undone. Kept in memory only, for this tab.
 */
let keptEdit: { edit: BotEdit; saved: BotSettings } | null = null;

/** Drop any kept unsaved edits (for tests). */
export function forgetUnsavedBotEdits(): void {
  keptEdit = null;
}

/** Othex: the bot command center. The bot ships switched off. */
export default function BotPage() {
  const tz = useMemo(() => browserTimeZone(), []);
  const prefill = useCallback(
    (s: BotSettings): BotSettings => (s.timezone ? s : { ...s, timezone: tz }),
    [tz]
  );

  const [saved, setSaved] = useState<BotSettings | null>(null);
  const [status, setStatus] = useState<BotStatus | null>(null);
  const [edit, setEdit] = useState<BotEdit | null>(null);
  const draft = edit?.draft ?? null;
  const [loadError, setLoadError] = useState<string | null>(null);
  const [channels, setChannels] = useState<MeshChannel[]>([]);
  const [contacts, setContacts] = useState<MeshContact[]>([]);
  const [totals, setTotals] = useState<TotalsResponse | null>(null);
  const [commands, setCommands] = useState<CommandsResponse | null>(null);

  const [openId, setOpenId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState<Record<string, number>>({});
  const [errors, setErrors] = useState<Record<string, string | null>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [conflict, setConflict] = useState<ConflictState | null>(null);
  const [confirmOn, setConfirmOn] = useState(false);
  const [confirmKey, setConfirmKey] = useState(false);
  const [qrOpen, setQrOpen] = useState(false);
  const [pcName, setPcName] = useState('');
  const [showAllChecks, setShowAllChecks] = useState(false);

  const savedRef = useRef<BotSettings | null>(null);
  const statusRef = useRef<BotStatus | null>(null);
  /** The latest edit, updated at once (not on the next render). */
  const editRef = useRef<BotEdit | null>(null);
  const conflictRef = useRef<ConflictState | null>(null);
  conflictRef.current = conflict;
  /** Switch changes sent but not answered yet: shown on screen meanwhile. */
  const pendingRef = useRef<{ local: (d: BotSettings) => BotSettings }[]>([]);
  /** Saves run one at a time, each on what the one before it left saved. */
  const queueRef = useRef<Promise<unknown>>(Promise.resolve());
  const inFlightRef = useRef(0);
  /** Bumped on every settings answer; a refresh that started earlier is dropped. */
  const serverSeqRef = useRef(0);

  const commitEdit = useCallback((next: BotEdit | null) => {
    editRef.current = next;
    setEdit(next);
  }, []);

  /** Change what the form shows (typed fields wait for Save). */
  const setDraft = useCallback(
    (change: (d: BotSettings) => BotSettings) => {
      const e = editRef.current;
      if (e) commitEdit({ ...e, draft: change(e.draft) });
    },
    [commitEdit]
  );

  /** Take new saved settings from the server, keeping unsaved edits. */
  const applyServer = useCallback(
    (s: BotSettings, st: BotStatus, opts: { dropChannel?: string } = {}) => {
      const old = savedRef.current;
      const e = editRef.current;
      let next: BotEdit =
        e && old
          ? rebaseEdit(prefill(old), prefill(s), e.draft, e.base, s)
          : { draft: prefill(s), base: s };
      const gone = opts.dropChannel;
      if (gone && !(gone in s.channels)) {
        // A retired private channel key: never carried in the form, even
        // with an unsaved edit on it.
        next = {
          draft: withPath(next.draft, `channels.${gone}`, undefined),
          base: withPath(next.base, `channels.${gone}`, undefined),
        };
      }
      for (const p of pendingRef.current) next = { ...next, draft: p.local(next.draft) };
      commitEdit(next);
      setSaved(s);
      setStatus(st);
      savedRef.current = s;
      statusRef.current = st;
      serverSeqRef.current += 1;
    },
    [prefill, commitEdit]
  );

  /** Run `job` after every save before it (one request at a time). */
  const enqueue = useCallback(<T,>(job: () => Promise<T>): Promise<T> => {
    inFlightRef.current += 1;
    const run = queueRef.current.then(job, job).finally(() => {
      inFlightRef.current -= 1;
    });
    queueRef.current = run.catch(() => undefined);
    return run;
  }, []);

  /** Load the saved settings and the effective state again (skipped while saving). */
  const refreshSettings = useCallback(async () => {
    if (inFlightRef.current > 0 || conflictRef.current) return;
    const seq = serverSeqRef.current;
    try {
      const res = await botApi.getSettings();
      if (seq !== serverSeqRef.current || inFlightRef.current > 0 || conflictRef.current) return;
      applyServer(res.settings, res.status);
    } catch {
      // keep what is shown; the next refresh tries again
    }
  }, [applyServer]);

  const refreshTotals = useCallback(async () => {
    try {
      setTotals(await botApi.getTotals(7));
    } catch {
      // keep the last totals
    }
    try {
      setCommands(await botApi.getCommands(7));
    } catch {
      // per-command counts are optional
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await botApi.getSettings();
        if (cancelled) return;
        const kept = keptEdit;
        keptEdit = null;
        if (kept) {
          // Unsaved edits from the last visit: carried onto what is saved now.
          savedRef.current = kept.saved;
          editRef.current = kept.edit;
          setMessage('Your unsaved bot changes are still here. Save or undo them.');
        }
        applyServer(res.settings, res.status);
        setPcName(res.settings.private_channel.name);
      } catch (err) {
        if (!cancelled) setLoadError(friendlyError(err));
      }
    })();
    botApi
      .getChannels()
      .then((list) => !cancelled && setChannels(list))
      .catch(() => undefined);
    botApi
      .getContacts()
      .then((list) => !cancelled && setContacts(list))
      .catch(() => undefined);
    void refreshTotals();
    // The effective state (pause, quiet hours, channels on the radio) changes
    // on its own: refresh it with the totals.
    const timer = window.setInterval(() => {
      void refreshTotals();
      void refreshSettings();
    }, TOTALS_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [applyServer, refreshTotals, refreshSettings]);

  const noteSaved = (section: string) => {
    const at = Date.now();
    setNotes((n) => ({ ...n, [section]: at }));
    window.setTimeout(
      () => setNotes((n) => (n[section] === at ? { ...n, [section]: 0 } : n)),
      SAVED_NOTE_MS
    );
  };

  /**
   * PATCH with the revision and the saved values the change was made on, so a
   * save over a change made elsewhere is merged field by field or shown as a
   * conflict. Saves are queued; `build` runs when this one's turn comes.
   */
  const send = (
    section: string,
    build: () => Built,
    opts: {
      /** Called with the answer, before it is applied. */
      settled?: () => void;
      keepMine?: (fields: ConflictField[]) => Promise<unknown>;
    } = {}
  ): Promise<boolean> =>
    enqueue(async () => {
      const { body, base } = build();
      const st = statusRef.current;
      const full: Record<string, unknown> = { ...body };
      if (st?.revision) {
        full._base_revision = st.revision;
        full._base = base;
      }
      setErrors((e) => ({ ...e, [section]: null }));
      try {
        const res = await botApi.patchSettings(full);
        opts.settled?.();
        applyServer(res.settings, res.status);
        noteSaved(section);
        return true;
      } catch (err) {
        opts.settled?.();
        if (isConflict(err)) {
          applyServer(err.detail.settings, err.detail.status);
          const fields = err.detail.conflicts;
          const keep = opts.keepMine;
          setConflict({ fields, keepMine: () => (keep ? keep(fields) : Promise.resolve()) });
        } else {
          setErrors((e) => ({ ...e, [section]: friendlyError(err) }));
        }
        return false;
      }
    });

  /** What is saved now for `keys` (the base of a switch change). */
  const savedNow = (keys: string[]): Record<string, unknown> =>
    savedRef.current ? pick(savedRef.current, keys) : {};

  /**
   * Switches and chips save at once; the form shows the change right away.
   * `patch` may be a function of the saved settings at send time (for maps
   * saved whole, like channels). `local` is what changes on screen.
   */
  const autosave = (
    section: string,
    patch: Partial<BotSettings> | ((s: BotSettings) => Partial<BotSettings>),
    local?: (d: BotSettings) => BotSettings
  ): Promise<boolean> => {
    const e = editRef.current;
    if (!e) return Promise.resolve(false);
    const show =
      local ?? ((d: BotSettings) => withPatch(d, typeof patch === 'function' ? {} : patch));
    const entry = { local: show };
    pendingRef.current = [...pendingRef.current, entry];
    commitEdit({ ...e, draft: show(e.draft) });
    return send(
      section,
      () => {
        const s = savedRef.current;
        const body = (typeof patch === 'function' ? (s ? patch(s) : {}) : patch) as Record<
          string,
          unknown
        >;
        return { body, base: savedNow(Object.keys(body)) };
      },
      {
        settled: () => {
          pendingRef.current = pendingRef.current.filter((p) => p !== entry);
        },
        keepMine: () => autosave(section, patch, local),
      }
    ).then((ok) => {
      if (!ok) {
        // Undo only what this switch changed (and nothing typed since).
        const s = savedRef.current;
        const cur = editRef.current;
        if (s && cur) {
          const shown = prefill(s);
          commitEdit({ ...cur, draft: rebaseDraft(show(shown), shown, cur.draft) });
        }
      }
      return ok;
    });
  };

  const saveSection = async (section: SectionId) => {
    if (!editRef.current) return;
    const keys = (SECTION_KEYS[section] ?? []) as string[];
    setBusy(true);
    try {
      await send(
        section,
        () => {
          const e = editRef.current as BotEdit;
          return { body: pick(e.draft, keys), base: pick(e.base, keys) };
        },
        {
          // Keep mine: the clashing fields now go over what is saved now; the
          // other fields keep their own base (a change made elsewhere to a
          // field not edited here is never undone).
          keepMine: (fields) => {
            const s = savedRef.current;
            const e = editRef.current;
            if (s && e) {
              let base = e.base;
              for (const f of fields) base = withPath(base, f.path, atPath(s, f.path));
              commitEdit({ ...e, base });
            }
            return saveSection(section);
          },
        }
      );
    } finally {
      setBusy(false);
    }
  };

  const discardSection = (section: SectionId) => {
    const e = editRef.current;
    if (!saved || !e) return;
    const keys = (SECTION_KEYS[section] ?? []) as string[];
    commitEdit({
      draft: { ...e.draft, ...pick(prefill(saved), keys) },
      base: { ...e.base, ...pick(saved, keys) },
    });
    setErrors((er) => ({ ...er, [section]: null }));
  };

  const dirtyBySection = useMemo(() => {
    const out: Partial<Record<SectionId, boolean>> = {};
    if (!saved || !draft) return out;
    const base = prefill(saved);
    for (const [id, keys] of Object.entries(SECTION_KEYS)) {
      out[id as SectionId] = keysDirty(base, draft, keys);
    }
    return out;
  }, [saved, draft, prefill]);
  const anyDirty = Object.values(dirtyBySection).some(Boolean);
  const anyDirtyRef = useRef(false);
  anyDirtyRef.current = anyDirty;

  // Warn before leaving the page with unsaved edits.
  useEffect(() => {
    if (!anyDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [anyDirty]);

  // Changing pages inside the app unmounts this one: keep unsaved edits.
  useEffect(
    () => () => {
      const e = editRef.current;
      const s = savedRef.current;
      keptEdit = anyDirtyRef.current && e && s ? { edit: e, saved: s } : null;
    },
    []
  );

  const setMaster = async (on: boolean) => {
    setBusy(true);
    setMessage(null);
    try {
      const ok = await send('master', () => ({
        body: { enabled: on },
        base: savedNow(['enabled']),
      }));
      if (ok) setMessage(on ? 'The bot is on.' : 'The bot is off.');
    } finally {
      setBusy(false);
      setConfirmOn(false);
    }
  };

  const generateKey = async () => {
    setBusy(true);
    setMessage(null);
    try {
      await enqueue(async () => {
        const old = savedRef.current?.private_channel.key_hex.toUpperCase() || undefined;
        try {
          const res = await botApi.generateKey(pcName.trim() || undefined);
          applyServer(res.settings, res.status, { dropChannel: old });
          setPcName(res.settings.private_channel.name);
          setMessage('New private channel key made. Share the new link with your group.');
        } catch (err) {
          setErrors((e) => ({ ...e, access: friendlyError(err) }));
        }
      });
    } finally {
      setBusy(false);
      setConfirmKey(false);
    }
  };

  const resolveConflict = async (keepMine: boolean) => {
    if (!conflict) return;
    const c = conflict;
    setConflict(null);
    conflictRef.current = null;
    if (keepMine) {
      setBusy(true);
      try {
        await c.keepMine();
      } finally {
        setBusy(false);
      }
      return;
    }
    // Use the saved values for the clashing fields (form and base).
    const s = savedRef.current;
    const e = editRef.current;
    if (s && e) {
      const shown = prefill(s);
      let next = e;
      for (const f of c.fields) {
        next = {
          draft: withPath(next.draft, f.path, atPath(shown, f.path)),
          base: withPath(next.base, f.path, atPath(s, f.path)),
        };
      }
      commitEdit(next);
    }
  };

  const channelRows = useMemo(() => {
    if (!draft) return [];
    const rows: { key: string; name: string; weak: boolean; isPrivate: boolean }[] = [];
    const seen = new Set<string>();
    const pk = draft.private_channel.key_hex.toUpperCase();
    if (pk) {
      rows.push({ key: pk, name: draft.private_channel.name, weak: false, isPrivate: true });
      seen.add(pk);
    }
    for (const ch of channels) {
      const key = ch.key.toUpperCase();
      if (seen.has(key)) continue;
      seen.add(key);
      rows.push({
        key,
        name: ch.is_hashtag && !ch.name.startsWith('#') ? `#${ch.name}` : ch.name,
        weak: ch.is_hashtag,
        isPrivate: false,
      });
    }
    for (const key of Object.keys(draft.channels)) {
      if (seen.has(key)) continue;
      seen.add(key);
      // Not on the radio and no name: a short id, never part of the key.
      rows.push({ key, name: `Channel ${channelId(key)}`, weak: false, isPrivate: false });
    }
    return rows;
  }, [draft, channels]);

  /** Channel name for a key, never the key (a private channel's secret). */
  const channelNameFor = (key: string): string | null =>
    channelRows.find((r) => r.key === key.toUpperCase())?.name ?? null;

  if (loadError) {
    return (
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-4xl py-4">
          <PageHeader title="Bot" icon={<Bot className="h-5 w-5" />} />
          <div className="px-4">
            <Banner tone="warn" className="rounded-[10px]">
              Could not load the bot settings. {loadError}
            </Banner>
          </div>
        </div>
      </div>
    );
  }
  if (!draft || !status || !saved) {
    return (
      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-4xl">
          <PageSkeleton label="Loading the bot settings" rows={6} />
        </div>
      </div>
    );
  }

  const check = botChecklist(saved, status);
  const failing = check.items.filter((i) => !i.ok);
  const passing = check.items.filter((i) => i.ok);
  const today = totals?.today;
  const answeredTrend = (totals?.outcomes ?? [])
    .slice()
    .reverse()
    .map((d) => d.answered);
  const registry: CommandInfo[] = status.commands ?? commands?.commands ?? [];
  const statsFor = (name: string) => commands?.commands.find((c) => c.name === name)?.today;
  const offRadio = new Set(status.channels_off_radio ?? []);
  const enabledChannels = Object.values(saved.channels).filter((r) => r.enabled).length;
  const cmdsOn = commandsOn(saved, registry);
  const askOn = Boolean(saved.commands.ask);
  const keyFound = status.key_file.status === 'found';
  const now = status.now ?? Date.now() / 1000;
  const nextQuiet = status.quiet?.next_change_at ?? null;

  const llmTile = !askOn ? 'ask off' : keyFound ? 'Ready' : 'No key';
  const quietTile = !saved.quiet.enabled
    ? 'Off'
    : status.quiet?.active
      ? 'Quiet now'
      : `${saved.quiet.start}-${saved.quiet.end}`;
  const quietHint =
    saved.quiet.enabled && nextQuiet
      ? `${status.quiet?.active ? 'Ends' : 'Starts'} ${inText(nextQuiet - now)}`
      : 'Answers at any hour';

  const setChannel = (
    key: string,
    patch: Partial<{ enabled: boolean; limit_seconds: number | null }>
  ) =>
    setDraft((d) => {
      const cur = d.channels[key] ?? { enabled: false, limit_seconds: null };
      return { ...d, channels: { ...d.channels, [key]: { ...cur, ...patch } } };
    });
  const toggleChannel = (key: string, on: boolean) => {
    const off = { enabled: false, limit_seconds: null };
    // Channels are saved as a whole: send what is saved when the save goes
    // out (not when tapped) with this one switch changed, and keep any typed
    // gaps on screen.
    void autosave(
      'rules',
      (s) => ({ channels: { ...s.channels, [key]: { ...(s.channels[key] ?? off), enabled: on } } }),
      (d) => ({
        ...d,
        channels: {
          ...d.channels,
          [key]: { ...(d.channels[key] ?? savedRef.current?.channels[key] ?? off), enabled: on },
        },
      })
    );
  };

  const pcBytes = utf8Bytes(pcName.trim());
  const pcTooLong = pcBytes > 31;

  const dirtyNote = (id: SectionId, text: string) =>
    dirtyBySection[id] ? `Not saved yet · ${text}` : text;

  const summaries: Record<SectionId, string> = {
    rules: dirtyNote(
      'rules',
      `${enabledChannels} channel${enabledChannels === 1 ? '' : 's'} · DM ${
        saved.dm_enabled ? (saved.dm_open ? 'anyone' : 'allow-list') : 'off'
      } · ${cmdsOn} command${cmdsOn === 1 ? '' : 's'} on`
    ),
    access: `${saved.dm_allow.length} allowed · ${saved.admins.length} admin${
      saved.admins.length === 1 ? '' : 's'
    } · ${saved.ban_keys.length + saved.ban_names.length} banned · ${
      status.private_channel.key_hex
        ? `private channel ${saved.private_channel.name}`
        : 'no private channel'
    }`,
    limits: dirtyNote(
      'limits',
      `Gap ${saved.limits.global_seconds} s, person ${saved.limits.per_user_seconds} s, channel ${saved.limits.per_channel_seconds} s · LLM ${saved.limits.llm_user_daily}/${saved.limits.llm_global_daily} a day`
    ),
    quiet: dirtyNote('quiet', quietSummary(saved, status, now)),
    llm: dirtyNote('llm', `${saved.llm.model} · key file ${keyFound ? 'found' : 'missing'}`),
    test: 'Try a command and see the reply; nothing is sent',
    activity: today
      ? `Today: ${today.answered ?? today.replies} answered, ${today.skipped ?? 0} skipped`
      : 'What the bot heard and did',
  };

  const jump = (id: string) => {
    setOpenId(id);
    scrollToSection(id);
  };

  const testChannels: ChannelChoice[] = channelRows.map((r) => ({ key: r.key, name: r.name }));
  const llm = draft.llm;
  const setLlm = (patch: Partial<BotSettings['llm']>) =>
    setDraft((d) => ({ ...d, llm: { ...d.llm, ...patch } }));
  const setLimits = (patch: Partial<BotLimits>) =>
    setDraft((d) => ({ ...d, limits: { ...d.limits, ...patch } }));
  const setQuiet = (patch: Partial<BotSettings['quiet']>) =>
    setDraft((d) => ({ ...d, quiet: { ...d.quiet, ...patch } }));

  const commandRow = (c: CommandInfo) => {
    const st = statsFor(c.name);
    const stats =
      st && (st.heard || st.answered || st.skipped)
        ? ` Today: ${st.answered} answered, ${st.skipped} skipped${st.failed ? `, ${st.failed} failed` : ''}.`
        : '';
    // A game has no switch of its own: the games switch turns the set on and off.
    const sw = c.group ?? c.name;
    const member = sw !== c.name ? ` Turned on and off with !${sw}.` : '';
    return (
      <SwitchRow
        key={c.name}
        name={c.who === 'admin' ? `!${c.usage.replace(/^!/, '')}` : c.usage}
        hint={`${c.help}${c.aliases.length ? ` Also: ${c.aliases.join(', ')}.` : ''}${member}${stats}`}
        checked={Boolean(draft.commands[sw])}
        disabled={Boolean(member)}
        onCheckedChange={(v) => void autosave('rules', { commands: { [sw]: v } })}
      />
    );
  };

  return (
    <div className="flex-1">
      <div className="mx-auto flex max-w-4xl flex-col gap-4 pb-10 pt-2">
        <PageHeader
          title="Bot"
          icon={<Bot className="h-5 w-5" />}
          summary="Answers commands in the chats you choose."
        />
        <div className="flex flex-col gap-4 px-4">
          {status.bots_disabled ? (
            <Banner tone="off" className="rounded-[10px]">
              Bots are switched off on this server
              {status.bots_disabled === 'env' ? ' (MESHCORE_DISABLE_BOTS)' : ' until it restarts'}.
              You can still change settings and run tests. Nothing is sent.
            </Banner>
          ) : null}

          {/* Summary first */}
          <div className="grid grid-cols-2 gap-2 lg:grid-cols-5">
            {/* Othex 1.2.0: a compact row on phones, a tile in the wide five-tile row */}
            <div
              className="col-span-2 flex min-h-14 items-center justify-between gap-3 rounded-[10px] bg-card px-3 py-2 lg:col-span-1 lg:flex-col lg:items-stretch lg:justify-start lg:gap-1 lg:p-3"
              data-testid="bot-state-tile"
            >
              <div className="flex min-w-0 flex-col gap-0.5 lg:gap-1">
                <div className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
                  <ToneDot tone={check.tone} />
                  <span className="truncate">State</span>
                </div>
                <span className="truncate text-base font-medium leading-tight text-foreground lg:text-xl">
                  {check.title}
                </span>
              </div>
              <div
                className="shrink-0 text-right text-xs text-muted-foreground lg:text-left"
                data-testid="bot-state-hint"
              >
                {check.state === 'answering'
                  ? 'Allowed commands get answers'
                  : `${failing.length} reason${failing.length === 1 ? '' : 's'} below`}
              </div>
            </div>
            <StatTile
              label="Answered today"
              value={today ? (today.answered ?? today.replies) : '–'}
              sparkline={
                answeredTrend.length > 1 ? (
                  <Sparkline values={answeredTrend} tone="ok" label="Answered per day" />
                ) : undefined
              }
              hint={today ? `${today.triggers} heard` : undefined}
            />
            <StatTile
              label="Skipped today"
              value={today ? (today.skipped ?? Math.max(0, today.triggers - today.replies)) : '–'}
              hint={today?.failed ? `${today.failed} failed` : 'Rules, limits or quiet'}
            />
            <StatTile
              label="Quiet hours"
              value={quietTile}
              tone={status.quiet?.active ? 'off' : undefined}
              hint={quietHint}
            />
            <StatTile
              label="LLM"
              value={llmTile}
              tone={askOn ? (keyFound ? 'ok' : 'warn') : undefined}
              hint={`${today?.llm_calls ?? 0} of ${saved.limits.llm_global_daily} today`}
            />
          </div>

          {/* What would actually happen (from the saved settings) */}
          <section
            aria-labelledby="bot-now"
            className="flex flex-col gap-2 rounded-[10px] bg-card p-4"
            data-testid="bot-effective"
          >
            {/* Othex 1.2.0: the master switch sits beside the state, at the top. Both
                keep their natural width as the flex basis (never flex-1's 0 basis), so
                on a phone the switch wraps to its own line instead of overlapping. */}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1" data-testid="bot-now-row">
              <div
                className="flex min-w-0 flex-[1_1_auto] items-center gap-2"
                data-testid="bot-now-state"
              >
                <ToneDot tone={check.tone} />
                <h2 id="bot-now" className="text-sm font-medium text-foreground">
                  Right now: {check.title}
                </h2>
              </div>
              <SwitchRow
                name="Bot on"
                hint={saved.enabled ? 'Turn off to stop all replies right away.' : undefined}
                className="min-w-0 max-w-full flex-[0_1_auto]"
                checked={saved.enabled}
                disabled={busy}
                onCheckedChange={(next) => (next ? setConfirmOn(true) : void setMaster(false))}
              />
            </div>
            {/* Said once: the reasons below explain it when something blocks */}
            {failing.length === 0 ? (
              <p className="text-sm text-muted-foreground">{check.headline}</p>
            ) : null}
            {failing.length > 0 ? (
              <ul className="flex flex-col gap-1" aria-label="Why it is not answering">
                {failing.map((item) => (
                  <li
                    key={item.id}
                    data-check={item.id}
                    data-ok="false"
                    className="flex min-h-[44px] items-center gap-3"
                  >
                    <ToneDot tone={checkTone(item)} />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm text-foreground">{item.label}</p>
                      <p className="text-xs text-muted-foreground">{item.detail}</p>
                    </div>
                    {item.id === 'paused' ? (
                      <Button
                        type="button"
                        className="min-h-[44px] font-normal"
                        disabled={busy}
                        onClick={() => void autosave('master', { paused: false, paused_until: 0 })}
                      >
                        Resume
                      </Button>
                    ) : null}
                  </li>
                ))}
              </ul>
            ) : null}
            <button
              type="button"
              aria-expanded={showAllChecks}
              onClick={() => setShowAllChecks((v) => !v)}
              className="min-h-[44px] self-start rounded-[10px] text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {showAllChecks ? 'Hide passing checks' : `${passing.length} checks pass`}
            </button>
            {showAllChecks ? (
              <ul className="flex flex-col gap-1" aria-label="Passing checks">
                {passing.map((item) => (
                  <li
                    key={item.id}
                    data-check={item.id}
                    data-ok="true"
                    className="flex min-h-[44px] items-center gap-3"
                  >
                    <ToneDot tone="ok" />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm text-foreground">{item.label}</p>
                      <p className="text-xs text-muted-foreground">{item.detail}</p>
                    </div>
                  </li>
                ))}
              </ul>
            ) : null}
            <p className="text-xs text-muted-foreground" data-testid="bot-saved-summary">
              Saved settings: {savedSummary(saved, registry)}
              {notes.master ? ' · Saved' : ''}
            </p>
            {message ? (
              <p role="status" className="text-xs text-muted-foreground">
                {message}
              </p>
            ) : null}
            {errors.master ? (
              <p role="alert" className="text-xs text-muted-foreground">
                {errors.master}
              </p>
            ) : null}
          </section>

          <JumpNav items={JUMPS} openId={openId} onJump={jump} />

          <SectionGroup openId={openId} onOpenChange={setOpenId}>
            {/* ---------------------------------------------------- Rules */}
            <Section id="rules" title="Rules" summary={summaries.rules}>
              <SubHead>Where it answers</SubHead>
              <SwitchRow
                name="Direct messages"
                hint="Answer commands sent straight to this radio. Your own other radios can always message the bot, even with this off."
                checked={draft.dm_enabled}
                onCheckedChange={(v) => void autosave('rules', { dm_enabled: v })}
              />
              <SwitchRow
                name="Answer anyone by direct message"
                hint="Off: only allowed senders and admins get answers (see Access)."
                checked={draft.dm_open}
                onCheckedChange={(v) => void autosave('rules', { dm_open: v })}
              />
              {channelRows.length === 0 ? (
                <p className="py-2 text-sm text-muted-foreground">No channels yet.</p>
              ) : (
                <ul className="flex flex-col">
                  {channelRows.map((row) => {
                    const rule = draft.channels[row.key];
                    const hints = [
                      row.isPrivate ? 'Private bot channel' : null,
                      row.weak ? 'Hashtag channel (anyone can join)' : null,
                      offRadio.has(row.key)
                        ? 'Not on the protected radio, so the bot stays quiet here'
                        : null,
                    ].filter(Boolean);
                    return (
                      <li key={row.key}>
                        <SwitchRow
                          name={row.name}
                          hint={hints.length ? hints.join(' · ') : undefined}
                          checked={Boolean(rule?.enabled)}
                          onCheckedChange={(v) => toggleChannel(row.key, v)}
                        />
                        {rule?.enabled ? (
                          <FieldRow
                            label="Gap on this channel (seconds)"
                            hint="Empty uses the per-channel limit."
                            htmlFor={`gap-${row.key}`}
                            layout="inline"
                          >
                            <div className="w-28">
                              <NumberInput
                                id={`gap-${row.key}`}
                                value={rule.limit_seconds}
                                allowEmpty
                                placeholder={`${draft.limits.per_channel_seconds}`}
                                onChange={(v) => setChannel(row.key, { limit_seconds: v })}
                              />
                            </div>
                          </FieldRow>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}

              <SubHead>Commands for everyone</SubHead>
              {registry.filter((c) => c.who !== 'admin' && !c.group).map(commandRow)}
              <FieldRow label="Weather units" htmlFor="bot-units" layout="inline">
                <select
                  id="bot-units"
                  value={draft.weather_units}
                  onChange={(e) =>
                    void autosave('rules', {
                      weather_units: e.target.value as BotSettings['weather_units'],
                    })
                  }
                  className={cn(inputClass, 'w-44')}
                >
                  <option value="imperial">°F, mph</option>
                  <option value="metric">°C, km/h</option>
                </select>
              </FieldRow>

              {registry.some((c) => c.group) ? (
                <>
                  <SubHead>Games</SubHead>
                  <p className="pb-1 text-xs text-muted-foreground">
                    Play-money games, off until you turn them on. One switch covers them all. Every
                    game command starts with ! (for example !bj 50), so ordinary chat never starts
                    one. Coins are kept per person; a game left for 15 minutes ends and its bet
                    comes back. The bot never sends anything unless someone plays.
                  </p>
                  {registry.filter((c) => c.who !== 'admin' && c.group).map(commandRow)}
                </>
              ) : null}

              <SubHead>Admin commands</SubHead>
              <p className="pb-1 text-xs text-muted-foreground">
                Only admins can use these, only by direct message, typed with ! in front (for
                example !status). They never turn the master switch on.
              </p>
              {registry.filter((c) => c.who === 'admin').map(commandRow)}

              <SubHead>Intro</SubHead>
              <FieldRow
                label="Intro before the command list"
                hint="Sent with help. One line, up to 140 characters. Empty sends only the list."
                htmlFor="bot-intro"
              >
                <input
                  id="bot-intro"
                  value={draft.onboarding.text}
                  maxLength={140}
                  placeholder="Hi, I'm the Acme Outdoor bot."
                  onChange={(e) =>
                    setDraft((d) => ({
                      ...d,
                      onboarding: { ...d.onboarding, text: e.target.value },
                    }))
                  }
                  className={inputClass}
                />
              </FieldRow>
              <FieldRow
                label="Bot name"
                hint="The name the bot gives when asked who it is. Replies start with just bot: so other bots know them. Up to 20 characters, no colon. Texts starting with this or an old name are never taken as commands."
                htmlFor="bot-label"
              >
                <input
                  id="bot-label"
                  value={draft.label ?? ''}
                  maxLength={20}
                  placeholder="Othex bot"
                  onChange={(e) => setDraft((d) => ({ ...d, label: e.target.value }))}
                  className={inputClass}
                />
              </FieldRow>
              <SwitchRow
                name="Greet new people"
                hint="Send the intro and list once to someone's first direct message, even if it is not a command."
                checked={draft.onboarding.first_contact}
                onCheckedChange={(v) =>
                  void autosave('rules', {
                    onboarding: { first_contact: v } as BotSettings['onboarding'],
                  })
                }
              />
              <SaveRow
                dirty={Boolean(dirtyBySection.rules)}
                busy={busy}
                note={Boolean(notes.rules)}
                error={errors.rules ?? null}
                onSave={() => void saveSection('rules')}
                onDiscard={() => discardSection('rules')}
              />
            </Section>

            {/* ---------------------------------------------------- Access */}
            <Section id="access" title="Access" summary={summaries.access}>
              <SubHead>Allowed senders</SubHead>
              <p className="pb-1 text-xs text-muted-foreground">
                People who get answers by direct message when &quot;Answer anyone&quot; is off. Pick
                from contacts, or type at least 12 characters of a key.
              </p>
              <ContactPicker
                label="Add an allowed sender"
                values={draft.dm_allow}
                contacts={contacts}
                onChange={(v) => void autosave('access', { dm_allow: v })}
              />
              <SubHead>Admins</SubHead>
              <p className="pb-1 text-xs text-muted-foreground">
                By direct message, admins skip the allow-lists, bans, quiet hours and per-person
                limits, and can use the admin commands. Channel senders cannot be verified, so admin
                rights never apply on channels. Full keys only.
              </p>
              <ContactPicker
                label="Add an admin"
                values={draft.admins}
                contacts={contacts}
                fullKeyOnly
                onChange={(v) => void autosave('access', { admins: v })}
              />
              <SubHead>Banned</SubHead>
              <ContactPicker
                label="Ban someone by key"
                values={draft.ban_keys}
                contacts={contacts}
                emptyText="Nobody banned by key."
                onChange={(v) => void autosave('access', { ban_keys: v })}
              />
              <p className="pb-1 pt-3 text-xs text-muted-foreground">
                By name: names that start with these get no answer.
              </p>
              <div>
                <ListEditor
                  label="Ban by name"
                  items={draft.ban_names}
                  placeholder="Ban a name"
                  emptyText="No names banned."
                  onChange={(v) => void autosave('access', { ban_names: v })}
                />
              </div>
              <SwitchRow
                className="pt-2"
                name="Name allow-list on channels (weak)"
                hint="Only listed names get answers on channels. Anyone can pick any name, so this is a filter, not security."
                checked={draft.name_allow_enabled}
                onCheckedChange={(v) => void autosave('access', { name_allow_enabled: v })}
              />
              {draft.name_allow_enabled ? (
                <ListEditor
                  label="Add an allowed name"
                  items={draft.name_allow}
                  placeholder="Exact name"
                  emptyText="No names yet, so nobody gets answers on channels."
                  onChange={(v) => void autosave('access', { name_allow: v })}
                />
              ) : null}

              <SubHead>Private bot channel</SubHead>
              <p className="pb-1 text-xs text-muted-foreground">
                A channel with a secret key. Everyone you share it with can use the bot, even with
                the name allow-list on.
              </p>
              <FieldRow
                label="Channel name"
                hint="Used when you make a new key."
                htmlFor="bot-pc-name"
              >
                <input
                  id="bot-pc-name"
                  value={pcName}
                  maxLength={31}
                  aria-invalid={pcTooLong}
                  onChange={(e) => setPcName(e.target.value)}
                  className={inputClass}
                />
              </FieldRow>
              {pcTooLong ? (
                <p className="text-xs text-muted-foreground" role="alert">
                  Too long for a radio slot: {pcBytes} of 31 bytes (accented letters and emoji take
                  more than one).
                </p>
              ) : null}
              {status.private_channel.key_hex ? (
                <PrivateChannelRadio keyHex={status.private_channel.key_hex} />
              ) : (
                <p className="text-xs text-muted-foreground">No key yet. Make one to share it.</p>
              )}
              <div className="flex flex-wrap gap-2 pt-2">
                {status.private_channel.key_hex ? (
                  <Button
                    type="button"
                    className="min-h-[44px] font-normal"
                    onClick={() => setQrOpen(true)}
                  >
                    Share (QR and link)
                  </Button>
                ) : null}
                <Button
                  type="button"
                  variant={status.private_channel.key_hex ? 'secondary' : 'default'}
                  className="min-h-[44px] font-normal"
                  disabled={busy || pcTooLong}
                  onClick={() => setConfirmKey(true)}
                >
                  {status.private_channel.key_hex ? 'Generate new key' : 'Generate key'}
                </Button>
              </div>
              {notes.access ? (
                <p className="pt-2 text-xs text-muted-foreground" role="status">
                  Saved
                </p>
              ) : null}
              {errors.access ? (
                <p role="alert" className="pt-2 text-xs text-muted-foreground">
                  {errors.access}
                </p>
              ) : null}
            </Section>

            {/* ---------------------------------------------------- Limits */}
            <Section id="limits" title="Limits" summary={summaries.limits}>
              <p className="pb-2 text-xs text-muted-foreground">
                Replies are at most {status.limits.max_bytes} bytes each, in up to{' '}
                {status.limits.max_parts} parts.
              </p>
              <div className="grid gap-x-4 md:grid-cols-2">
                {LIMIT_FIELDS.map((f) => (
                  <FieldRow key={f.key} label={f.label} hint={f.hint} htmlFor={`limit-${f.key}`}>
                    <NumberInput
                      id={`limit-${f.key}`}
                      value={draft.limits[f.key]}
                      step={f.step}
                      onChange={(v) => setLimits({ [f.key]: v ?? 0 })}
                    />
                  </FieldRow>
                ))}
                <FieldRow
                  label="Ignore messages older than (seconds)"
                  hint="Old messages that arrive late get no answer."
                  htmlFor="bot-max-age"
                >
                  <NumberInput
                    id="bot-max-age"
                    value={draft.max_age_seconds}
                    onChange={(v) => setDraft((d) => ({ ...d, max_age_seconds: v ?? 0 }))}
                  />
                </FieldRow>
              </div>
              <SaveRow
                dirty={Boolean(dirtyBySection.limits)}
                busy={busy}
                note={Boolean(notes.limits)}
                error={errors.limits ?? null}
                onSave={() => void saveSection('limits')}
                onDiscard={() => discardSection('limits')}
              />
            </Section>

            {/* ---------------------------------------------------- Quiet hours */}
            <Section id="quiet" title="Quiet hours" summary={summaries.quiet}>
              <SwitchRow
                name="Quiet hours"
                hint="No answers during these hours. Admins still get answers by direct message."
                checked={draft.quiet.enabled}
                onCheckedChange={(v) =>
                  void autosave('quiet', {
                    quiet: { enabled: v } as BotSettings['quiet'],
                    // No time zone saved yet: turning quiet hours on saves the
                    // one filled in from this browser, so they follow it.
                    ...(v && !saved.timezone && tz && draft.timezone === tz
                      ? { timezone: tz }
                      : {}),
                  })
                }
              />
              <p className="pb-1 text-sm text-foreground" data-testid="bot-quiet-summary">
                {quietSummary(saved, status, now)}
                {saved.quiet.enabled && nextQuiet ? ` (at ${clockText(nextQuiet)})` : ''}
              </p>
              <div className="grid grid-cols-2 gap-4">
                <FieldRow label="From" htmlFor="bot-quiet-start">
                  <input
                    id="bot-quiet-start"
                    type="time"
                    value={draft.quiet.start}
                    onChange={(e) => setQuiet({ start: e.target.value })}
                    className={inputClass}
                  />
                </FieldRow>
                <FieldRow label="To" htmlFor="bot-quiet-end">
                  <input
                    id="bot-quiet-end"
                    type="time"
                    value={draft.quiet.end}
                    onChange={(e) => setQuiet({ end: e.target.value })}
                    className={inputClass}
                  />
                </FieldRow>
              </div>
              <FieldRow
                label="Time zone"
                hint={
                  saved.timezone
                    ? 'For example America/New_York.'
                    : `Filled in from this browser. Until you save, the server uses its own time${
                        status.server_timezone ? ` (${status.server_timezone})` : ''
                      }.`
                }
                htmlFor="bot-tz"
              >
                <input
                  id="bot-tz"
                  value={draft.timezone}
                  placeholder="America/New_York"
                  onChange={(e) => setDraft((d) => ({ ...d, timezone: e.target.value }))}
                  className={inputClass}
                />
              </FieldRow>
              <SaveRow
                dirty={Boolean(dirtyBySection.quiet)}
                canSave={Boolean(dirtyBySection.quiet) || (!saved.timezone && !!draft.timezone)}
                busy={busy}
                note={Boolean(notes.quiet)}
                error={errors.quiet ?? null}
                onSave={() => void saveSection('quiet')}
                onDiscard={() => discardSection('quiet')}
              />
            </Section>

            {/* ---------------------------------------------------- LLM */}
            <Section id="llm" title="LLM" summary={summaries.llm}>
              <p className="text-xs text-muted-foreground">
                The ask command gets short answers from {status.llm_url}. The key is read from a
                file on the server and is never shown here.
              </p>
              <div className="flex min-h-[44px] items-center gap-3">
                <ToneDot tone={keyFound ? 'ok' : 'warn'} />
                <div>
                  <p className="text-sm text-foreground" data-testid="key-file-status">
                    Key file: {keyFound ? 'found' : 'missing'}
                  </p>
                  <p className="text-xs text-muted-foreground" data-testid="key-file-env">
                    Set on the server with{' '}
                    <span className="font-mono">{status.key_file.env_name}</span>, not on this page.
                  </p>
                </div>
              </div>
              <FieldRow
                label="Model"
                hint="Any model name the provider offers. Check a new one with Test model in Test before you save."
                htmlFor="bot-model"
              >
                <input
                  id="bot-model"
                  value={llm.model}
                  maxLength={120}
                  spellCheck={false}
                  autoComplete="off"
                  onChange={(e) => setLlm({ model: e.target.value })}
                  className={cn(inputClass, 'font-mono')}
                />
              </FieldRow>
              <FieldRow
                label="Operator name"
                hint="Named in the ask instructions as the bot's operator. Optional."
                htmlFor="bot-operator"
              >
                <input
                  id="bot-operator"
                  value={llm.operator_name ?? ''}
                  maxLength={31}
                  onChange={(e) => setLlm({ operator_name: e.target.value })}
                  className={inputClass}
                />
              </FieldRow>
              <div className="grid gap-x-4 md:grid-cols-2">
                <FieldRow
                  label="Answer length (characters)"
                  hint="40 to 400. Up to 155 keeps an answer to one radio message; a longer one is cut at a word."
                  htmlFor="bot-answer-length"
                >
                  <NumberInput
                    id="bot-answer-length"
                    value={llm.answer_max_chars}
                    min={40}
                    max={400}
                    onChange={(v) => setLlm({ answer_max_chars: v ?? 135 })}
                  />
                </FieldRow>
                <FieldRow
                  label="Max tokens per answer"
                  hint="16 to 2000, thinking included. Only the final answer is cut to the answer length."
                  htmlFor="bot-max-tokens"
                >
                  <NumberInput
                    id="bot-max-tokens"
                    value={llm.max_tokens}
                    min={16}
                    max={2000}
                    onChange={(v) => setLlm({ max_tokens: v ?? 1000 })}
                  />
                </FieldRow>
                <FieldRow label="Timeout (seconds)" htmlFor="bot-timeout">
                  <NumberInput
                    id="bot-timeout"
                    value={llm.timeout_seconds}
                    min={1}
                    onChange={(v) => setLlm({ timeout_seconds: v ?? 20 })}
                  />
                </FieldRow>
                <FieldRow
                  label="Price per 1M input tokens ($)"
                  hint="Only for the cost estimate."
                  htmlFor="bot-price-in"
                >
                  <NumberInput
                    id="bot-price-in"
                    value={llm.price_in_per_m}
                    step={0.01}
                    onChange={(v) => setLlm({ price_in_per_m: v ?? 0 })}
                  />
                </FieldRow>
                <FieldRow
                  label="Price per 1M output tokens ($)"
                  hint="Only for the cost estimate."
                  htmlFor="bot-price-out"
                >
                  <NumberInput
                    id="bot-price-out"
                    value={llm.price_out_per_m}
                    step={0.01}
                    onChange={(v) => setLlm({ price_out_per_m: v ?? 0 })}
                  />
                </FieldRow>
              </div>
              <SaveRow
                dirty={Boolean(dirtyBySection.llm)}
                busy={busy}
                note={Boolean(notes.llm)}
                error={errors.llm ?? null}
                onSave={() => void saveSection('llm')}
                onDiscard={() => discardSection('llm')}
              />
            </Section>

            {/* ---------------------------------------------------- Test */}
            <Section id="test" title="Test" summary={summaries.test}>
              <TestPanel
                status={status}
                draft={draft}
                draftDirty={anyDirty}
                channels={testChannels}
              />
            </Section>

            {/* ---------------------------------------------------- Activity */}
            <Section id="activity" title="Activity" summary={summaries.activity}>
              <DailyTotals totals={totals} />
              <h3 className="pb-1 pt-5 text-sm text-muted-foreground">Log</h3>
              <ActivityPanel onNewEntries={() => void refreshTotals()} />
            </Section>
          </SectionGroup>
        </div>
      </div>

      <Dialog open={confirmOn} onOpenChange={setConfirmOn}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="font-normal">Turn the bot on?</DialogTitle>
            <DialogDescription>
              The bot will answer allowed commands on the channels and direct messages you chose,
              within your limits and quiet hours.
              {status.bots_disabled
                ? ' Bots are switched off on this server, so nothing is sent until that changes.'
                : status.read_only
                  ? ' The radio is listen-only, so nothing is sent until that changes.'
                  : ''}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter className="gap-2">
            <Button
              type="button"
              variant="secondary"
              className="min-h-[44px] font-normal"
              onClick={() => setConfirmOn(false)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              className="min-h-[44px] font-normal"
              disabled={busy}
              onClick={() => void setMaster(true)}
            >
              Turn on
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={confirmKey} onOpenChange={setConfirmKey}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="font-normal">Make a new private channel key?</DialogTitle>
            <DialogDescription>
              The old key stops working for the bot. Everyone needs the new link. Nothing is sent to
              the radio.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter className="gap-2">
            <Button
              type="button"
              variant="secondary"
              className="min-h-[44px] font-normal"
              onClick={() => setConfirmKey(false)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              className="min-h-[44px] font-normal"
              disabled={busy}
              onClick={() => void generateKey()}
            >
              Make new key
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {status.private_channel.key_hex ? (
        <PrivateChannelSheet
          open={qrOpen}
          onOpenChange={setQrOpen}
          status={status}
          onPut={() => {
            void refreshSettings();
            botApi
              .getChannels()
              .then(setChannels)
              .catch(() => undefined);
          }}
        />
      ) : null}

      <ConflictDialog
        conflicts={conflict?.fields ?? null}
        channelName={channelNameFor}
        busy={busy}
        onKeepMine={() => void resolveConflict(true)}
        onUseSaved={() => void resolveConflict(false)}
      />
    </div>
  );
}
