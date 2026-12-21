import { useEffect, useState } from 'react';

import { Button } from '../../components/ui/button';
import type { HealthStatus } from '../../types';
import type { ConfirmRequest } from '../ConfirmDialog';
import { Hint } from './bits';
import { radioApi, type ConnectionState } from './radioApi';
import { ago, countdown, linkLine, retryLine } from './radioFacts';

export const PAUSE_MINUTES = 30;

/** Ticks once a second while `on` (for the pause countdown and retry line). */
function useNow(on: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!on) return;
    const t = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(t);
  }, [on]);
  return now;
}

/** One-line summary for the closed Connection section. */
export function connectionSummary(
  health: HealthStatus | null,
  conn: ConnectionState | null | undefined
): string {
  const state = health?.radio_state ?? (health?.radio_connected ? 'connected' : 'disconnected');
  const line = linkLine(state, conn);
  return conn?.last_error && !conn.connected && !conn.paused
    ? `${line} · ${conn.last_error}`
    : line;
}

/**
 * Othex: pause and resume the radio link (nothing goes on air), with the
 * error in plain words and when the server tries next.
 */
export function ConnectionSection({
  health,
  conn,
  radioName,
  confirm,
  onChanged,
}: {
  health: HealthStatus | null;
  conn: ConnectionState | null;
  radioName: string;
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  /** Called with the new state after pause or resume. */
  onChanged: (conn: ConnectionState) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const live = Boolean(conn?.pause_until || (conn && !conn.connected && !conn.paused));
  const now = useNow(live);
  const state = health?.radio_state ?? (health?.radio_connected ? 'connected' : 'disconnected');
  const paused = Boolean(conn?.paused || state === 'paused');
  const retry = retryLine(conn, now);

  const run = async (req: ConfirmRequest, action: () => Promise<ConnectionState>) => {
    setMessage(null);
    if (!(await confirm(req))) return;
    setBusy(true);
    try {
      onChanged(await action());
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Something went wrong.');
    } finally {
      setBusy(false);
    }
  };

  const pause = (minutes: number | null) =>
    run(
      {
        title: minutes ? `Pause ${radioName} for ${minutes} min?` : `Pause ${radioName}?`,
        sends: minutes
          ? `Nothing goes on air. The server stops talking to the radio and picks it up again by itself in ${minutes} min.`
          : 'Nothing goes on air. The server stops talking to the radio until you resume.',
        confirmLabel: 'Pause',
      },
      () => radioApi.pause(minutes)
    );

  const resume = () =>
    run(
      {
        title: `Resume ${radioName}?`,
        sends:
          'The server opens the radio link again. Nothing is sent on air by the app; the radio may send its own startup advert.',
        confirmLabel: 'Resume',
      },
      () => radioApi.resume()
    );

  return (
    <div className="space-y-3" data-testid="othex-radio-connection">
      <div>
        <p className="text-sm text-foreground" role="status">
          {paused && conn?.pause_until
            ? `Paused · resumes by itself in ${countdown(conn.pause_until, now)}`
            : linkLine(state, conn, now)}
        </p>
        {conn?.last_error && !conn.connected && !paused && (
          <p className="text-sm text-muted-foreground">{conn.last_error}</p>
        )}
        {retry && <Hint>{retry}</Hint>}
        {conn?.last_ok_at && <Hint>Last good link {ago(conn.last_ok_at, now)}</Hint>}
        {health?.connection_info && <Hint>Via {health.connection_info}</Hint>}
      </div>
      <div className="flex flex-wrap gap-2">
        {paused ? (
          <Button
            className="min-h-[44px] font-normal"
            disabled={busy}
            onClick={() => void resume()}
          >
            {busy ? 'Resuming...' : 'Resume now'}
          </Button>
        ) : (
          <>
            <Button
              variant="secondary"
              className="min-h-[44px] font-normal"
              disabled={busy}
              onClick={() => void pause(PAUSE_MINUTES)}
            >
              Pause for {PAUSE_MINUTES} min
            </Button>
            <Button
              variant="ghost"
              className="min-h-[44px] font-normal text-muted-foreground"
              disabled={busy}
              onClick={() => void pause(null)}
            >
              Pause connection
            </Button>
          </>
        )}
      </div>
      <Hint>
        Pausing frees the radio for another app. Messages heard while paused stay on the radio until
        it is picked up again.
      </Hint>
      {message && <Hint>{message}</Hint>}
    </div>
  );
}
