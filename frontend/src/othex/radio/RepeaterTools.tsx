import { useMemo, useState } from 'react';
import { ChevronRight, LogIn, Route, TerminalSquare } from 'lucide-react';

import { api } from '../../api';
import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import { loginOutcomeFrom, type LoginOutcome } from '../../hooks/useRepeaterDashboard';
import type { Contact, PathDiscoveryRoute } from '../../types';
import { getEffectiveContactRoute } from '../../utils/pathUtils';
import { cn } from '@/lib/utils';
import type { ConfirmRequest } from '../ConfirmDialog';
import { HopChain, type HopChainNode } from '../HopChain';
import { navigateOthex, openNodePage, useOthexShellContext } from '../nav';
import { isFullPublicKey, othexApi, useOthexData, type DirectoryNode } from '../networkApi';
import { shortKey, timeAgo } from '../format';
import { Hint } from './bits';
import { plainRadioError } from './radioFacts';
import { hopsText, routeChain } from './repeaterRoute';
import { SnrBars } from './SnrBars';

export const REPEATER_QUICK_COMMANDS: { command: string; label: string }[] = [
  { command: 'ver', label: 'Firmware version' },
  { command: 'clock', label: 'Clock' },
  { command: 'neighbors', label: 'Neighbors' },
  { command: 'get radio', label: 'Radio settings' },
];

const REPEATER = 2;
const FIRST_ROWS = 12;

export interface RepeaterRow {
  publicKey: string;
  name: string;
  lastHeard: number | null;
  snr: number | null;
  hops: number | null;
  contact: Contact | null;
}

/** Pure: repeaters from contacts and the heard-node directory, newest first. */
export function repeaterRows(contacts: Contact[], nodes: DirectoryNode[]): RepeaterRow[] {
  const byKey = new Map<string, RepeaterRow>();
  for (const c of contacts) {
    if (c.type !== REPEATER) continue;
    byKey.set(c.public_key.toLowerCase(), {
      publicKey: c.public_key,
      name: c.name || shortKey(c.public_key, 12),
      lastHeard: c.last_seen ?? null,
      snr: null,
      hops: null,
      contact: c,
    });
  }
  for (const n of nodes) {
    if (n.type !== REPEATER || !n.public_key) continue;
    const key = n.public_key.toLowerCase();
    const row = byKey.get(key);
    if (row) {
      row.snr = n.snr;
      row.hops = n.hops;
      row.lastHeard = Math.max(row.lastHeard ?? 0, n.last_heard ?? 0) || null;
      if (!row.contact?.name && n.name) row.name = n.name;
    } else {
      byKey.set(key, {
        publicKey: n.public_key,
        name: n.name || shortKey(n.public_key, 12),
        lastHeard: n.last_heard,
        snr: n.snr,
        hops: n.hops,
        contact: null,
      });
    }
  }
  return [...byKey.values()].sort((a, b) => (b.lastHeard ?? 0) - (a.lastHeard ?? 0));
}

/** End a message with a full stop unless it already has one. */
function sentence(text: string): string {
  return /[.!?]$/.test(text) ? text : `${text}.`;
}

function rowLine(r: RepeaterRow): string {
  return [
    r.lastHeard ? `heard ${timeAgo(r.lastHeard)}` : 'not heard yet',
    r.hops != null
      ? r.hops === 0
        ? 'heard directly'
        : `over ${r.hops} hop${r.hops === 1 ? '' : 's'}`
      : null,
  ]
    .filter(Boolean)
    .join(' · ');
}

type Result =
  | { kind: 'text'; text: string }
  | { kind: 'route'; title: string; nodes: HopChainNode[]; text: string; back?: HopChainNode[] };

/** Othex: one repeater's tools, inline under its row. */
function RepeaterPanel({
  row,
  contacts,
  me,
  confirm,
  disabled,
}: {
  row: RepeaterRow;
  contacts: Contact[];
  me: { name: string; publicKey: string | null };
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  disabled: boolean;
}) {
  const shell = useOthexShellContext();
  const [password, setPassword] = useState('');
  const [login, setLogin] = useState<LoginOutcome | null>(null);
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const name = row.name;
  const target = { name, publicKey: row.publicKey };
  const stored = row.contact ? getEffectiveContactRoute(row.contact) : null;
  const storedChain = routeChain(
    stored ? { path: stored.path, path_len: stored.pathLen } : null,
    me,
    target,
    contacts
  );

  const run = async (what: string, req: ConfirmRequest, action: () => Promise<Result | null>) => {
    if (!(await confirm(req))) return;
    setBusy(what);
    setResult(null);
    try {
      const r = await action();
      if (r) setResult(r);
    } catch (err) {
      setResult({
        kind: 'text',
        text: plainRadioError(err instanceof Error ? err.message : String(err)),
      });
    } finally {
      setBusy(null);
    }
  };

  const doLogin = () =>
    run(
      'login',
      {
        title: `Log in to ${name}?`,
        sends: `This sends one login request over the air to ${name}${password ? ' with the password you typed' : ' as a guest (no password)'}.`,
        confirmLabel: 'Log in',
      },
      async () => {
        let outcome: LoginOutcome;
        try {
          outcome = loginOutcomeFrom(await api.repeaterLogin(row.publicKey, password));
        } catch (err) {
          outcome = {
            ok: false,
            status: 'failed',
            message: err instanceof Error ? err.message : 'Login failed',
          };
        }
        setLogin(outcome);
        setPassword('');
        return null;
      }
    );

  const sendCommand = (command: string) =>
    run(
      'command',
      {
        title: `Send "${command}" to ${name}?`,
        sends: `This sends one repeater command over the air to ${name}.`,
        detail: command,
      },
      async () => ({
        kind: 'text',
        text: (await api.sendRepeaterCommand(row.publicKey, command)).response || 'No reply.',
      })
    );

  const trace = () =>
    run(
      'trace',
      {
        title: `Trace ${name}?`,
        // Othex: the trace goes straight to the repeater (no hops), never along the stored route
        sends: `This sends one direct trace packet to ${name} (no repeaters in between) and waits for its signal report.`,
      },
      async () => {
        const r = await api.requestTrace(row.publicKey);
        return {
          kind: 'route',
          title: 'Direct trace',
          nodes: routeChain(null, me, target, contacts, r.local_snr),
          text: `Direct, no repeaters in between. ${name} heard us at ${r.remote_snr ?? '?'} dB; we heard it at ${r.local_snr ?? '?'} dB.`,
        };
      }
    );

  const findPath = () =>
    run(
      'path',
      {
        title: `Find a path to ${name}?`,
        sends: `This floods a path-discovery request to ${name} and stores the route it reports back.`,
      },
      async () => {
        const r = await api.requestPathDiscovery(row.publicKey);
        const chain = (route: PathDiscoveryRoute, from: typeof me, to: typeof me) =>
          routeChain(route, from, to, contacts);
        return {
          kind: 'route',
          title: 'Path found',
          nodes: chain(r.forward_path, me, target),
          back: chain(r.return_path, target, me),
          text: `Out ${hopsText(r.forward_path.path_len)}, back ${hopsText(r.return_path.path_len)}. The route is stored for messages to ${name}.`,
        };
      }
    );

  const loggedIn = login?.ok === true;
  return (
    <div className="space-y-4 px-3 pb-3 pt-1" data-testid="othex-repeater-panel">
      <div className="space-y-1">
        {stored && stored.pathLen >= 0 ? (
          <>
            <HopChain nodes={storedChain} label={`Stored route to ${name}`} />
            <Hint>Stored route: {hopsText(stored.pathLen)}.</Hint>
          </>
        ) : (
          <Hint>No stored route: messages to {name} flood. Find path stores one.</Hint>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        <Button
          className="min-h-[44px] font-normal"
          disabled={disabled || !!busy}
          onClick={() => void trace()}
        >
          <Route className="mr-2 h-4 w-4" aria-hidden="true" />
          {busy === 'trace' ? 'Tracing...' : 'Trace'}
        </Button>
        <Button
          variant="secondary"
          className="min-h-[44px] font-normal"
          disabled={disabled || !!busy}
          onClick={() => void findPath()}
        >
          {busy === 'path' ? 'Finding...' : 'Find path'}
        </Button>
        {shell && row.contact && (
          <Button
            variant="ghost"
            className="min-h-[44px] font-normal text-muted-foreground"
            onClick={() =>
              navigateOthex('chats', {
                ...shell,
                activeConversation: { type: 'contact', id: row.publicKey, name },
              })
            }
          >
            <TerminalSquare className="mr-2 h-4 w-4" aria-hidden="true" />
            Open dashboard
          </Button>
        )}
        {isFullPublicKey(row.publicKey) && (
          <Button
            variant="ghost"
            className="min-h-[44px] font-normal text-primary"
            onClick={() => openNodePage(row.publicKey)}
          >
            View node
          </Button>
        )}
      </div>

      {result && (
        <div
          className="space-y-2 rounded-[10px] bg-surface-2 p-3"
          role="status"
          data-testid="othex-repeater-result"
        >
          {result.kind === 'route' ? (
            <>
              <HopChain nodes={result.nodes} label={result.title} />
              {result.back && <HopChain nodes={result.back} label="Return route" />}
              <p className="text-sm text-muted-foreground">{result.text}</p>
            </>
          ) : (
            <pre className="whitespace-pre-wrap break-words text-xs text-foreground select-text">
              {result.text}
            </pre>
          )}
        </div>
      )}

      <div className="space-y-2">
        <p className="text-sm text-foreground">Log in</p>
        {loggedIn ? (
          <Hint>Logged in. Commands below are answered.</Hint>
        ) : (
          <form
            className="flex flex-wrap gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void doLogin();
            }}
          >
            <Input
              type="password"
              autoComplete="off"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password"
              aria-label={`Password for ${name}`}
              className="h-11 min-w-0 flex-1"
              disabled={disabled || !!busy}
            />
            <Button
              type="submit"
              className="min-h-[44px] font-normal"
              disabled={disabled || !!busy}
            >
              <LogIn className="mr-2 h-4 w-4" aria-hidden="true" />
              {busy === 'login' ? 'Logging in...' : 'Log in'}
            </Button>
          </form>
        )}
        {!loggedIn && <Hint>Leave the password blank to log in as a guest.</Hint>}
        {login && !login.ok && (
          <p
            className="text-sm text-muted-foreground"
            role="alert"
            data-testid="othex-repeater-login-failed"
          >
            Not logged in:{' '}
            {sentence(plainRadioError(login.message ?? 'the repeater did not answer'))} Nothing else
            was sent.
          </p>
        )}
      </div>

      <div className="space-y-2">
        <p className="text-sm text-foreground">Commands</p>
        {!loggedIn && <Hint>Log in first; the repeater ignores commands otherwise.</Hint>}
        <div className="flex flex-wrap gap-2">
          {REPEATER_QUICK_COMMANDS.map((q) => (
            <Button
              key={q.command}
              variant="secondary"
              className="min-h-[44px] font-normal"
              disabled={disabled || !!busy || !loggedIn}
              onClick={() => void sendCommand(q.command)}
            >
              {q.label}
            </Button>
          ))}
        </div>
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (custom.trim()) void sendCommand(custom.trim());
          }}
        >
          <Input
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            placeholder="Other command"
            aria-label={`Command for ${name}`}
            className="h-11"
            disabled={disabled || !!busy || !loggedIn}
          />
          <Button
            type="submit"
            className="min-h-[44px] font-normal"
            disabled={disabled || !!busy || !loggedIn || !custom.trim()}
          >
            Send
          </Button>
        </form>
        {busy === 'command' && <Hint>Waiting for {name}...</Hint>}
      </div>
    </div>
  );
}

/**
 * Othex: heard repeaters as tappable rows (signal, hops, last heard). Tapping
 * one opens its tools inline: stored route, trace, find path, login, commands.
 */
export function RepeaterTools({
  contacts,
  confirm,
  disabled,
  me,
}: {
  contacts: Contact[];
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  disabled: boolean;
  me: { name: string; publicKey: string | null };
}) {
  const nodes = useOthexData((signal) => othexApi.nodes(30, signal), [], 120_000);
  const rows = useMemo(() => repeaterRows(contacts, nodes.data ?? []), [contacts, nodes.data]);
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, FIRST_ROWS);

  if (rows.length === 0)
    return (
      <Hint>{nodes.loading ? 'Looking for heard repeaters...' : 'No repeaters heard yet.'}</Hint>
    );

  return (
    <div className="space-y-1" data-testid="othex-repeater-tools">
      <Hint>
        Tap a repeater for its route, trace, login and commands. Each one asks before sending.
      </Hint>
      <ul className="space-y-1">
        {shown.map((r) => {
          const isOpen = open === r.publicKey;
          return (
            <li key={r.publicKey} className={cn('rounded-[10px]', isOpen ? 'bg-surface-2' : '')}>
              <button
                type="button"
                aria-expanded={isOpen}
                onClick={() => setOpen(isOpen ? null : r.publicKey)}
                className="flex min-h-[52px] w-full items-center gap-3 rounded-[10px] px-3 py-2 text-left hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                data-testid="othex-repeater-row"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-foreground">{r.name}</span>
                  <span className="block truncate text-xs text-muted-foreground">{rowLine(r)}</span>
                </span>
                <SnrBars snr={r.snr} />
                <ChevronRight
                  aria-hidden="true"
                  className={cn(
                    'h-4 w-4 shrink-0 text-muted-foreground transition-transform',
                    isOpen && 'rotate-90'
                  )}
                />
              </button>
              {isOpen && (
                <RepeaterPanel
                  row={r}
                  contacts={contacts}
                  me={me}
                  confirm={confirm}
                  disabled={disabled}
                />
              )}
            </li>
          );
        })}
      </ul>
      {rows.length > FIRST_ROWS && (
        <Button
          variant="ghost"
          className="min-h-[44px] font-normal text-muted-foreground"
          onClick={() => setAll(!all)}
        >
          {all ? 'Show fewer' : `Show all ${rows.length}`}
        </Button>
      )}
    </div>
  );
}

export function repeatersSummary(contacts: Contact[]): string {
  const n = contacts.filter((c) => c.type === REPEATER).length;
  return n ? `${n} repeater${n === 1 ? '' : 's'} known` : 'None heard yet';
}
