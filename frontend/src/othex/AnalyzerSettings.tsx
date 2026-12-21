// Othex 1.1.7: Settings > Mesh analyzer. One server-wide switch, off until turned on.

import { useEffect, useState } from 'react';

import { cn } from '../lib/utils';
import { getAnalyzerLookups, onAnalyzerSwitch, setAnalyzerLookups } from './chat/meshHeard';
import { ANALYZER_URL } from './networkApi';
import { SwitchRow } from './ui/SwitchRow';

const NOTE = 'text-xs leading-snug text-muted-foreground';

export function AnalyzerSettings({ className }: { className?: string }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let followed = false; // a change heard since this read started is newer than its answer
    // Changed on another page: the toggle follows.
    const stop = onAnalyzerSwitch((on) => {
      followed = true;
      setEnabled(on);
    });
    getAnalyzerLookups()
      .then((on) => live && !followed && setEnabled(on))
      .catch(() => live && !followed && setError('Could not read the setting from the server.'));
    return () => {
      live = false;
      stop();
    };
  }, []);

  const change = (on: boolean) => {
    setBusy(true);
    setError(null);
    setAnalyzerLookups(on)
      .then(setEnabled)
      .catch(() => setError('Not saved: the server did not answer. Try again.'))
      .finally(() => setBusy(false));
  };

  return (
    <div className={cn('space-y-1 px-2', className)}>
      <SwitchRow
        name="Analyzer lookups"
        hint="About 10 s and 60 s after each channel message this server sends, ask the public mesh analyzer how often it saw it. The chat then shows it next to the echoes, as in “2 echoes · mesh 33”."
        checked={enabled ?? false}
        disabled={enabled === null || busy}
        onCheckedChange={change}
      />
      <p className={NOTE}>
        One switch for this whole server: it covers every channel message sent from here, bot
        replies included, for everyone who uses this app. Each lookup gives the public analyzer the
        packet’s short hash and this server’s IP address; it only reads, and nothing from the radio
        is sent anywhere. With lookups on, the automatic resend waits for the first answer and skips
        a message the mesh already heard, and Resend is offered only when neither an echo nor the
        analyzer heard it.
      </p>
      <p className={NOTE}>
        Analyzer:{' '}
        <a
          href={ANALYZER_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary hover:underline"
        >
          {ANALYZER_URL.replace(/^https?:\/\//, '')}
        </a>
      </p>
      {error ? (
        <p role="alert" className={cn(NOTE, 'text-destructive')}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
