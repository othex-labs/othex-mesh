// Othex 1.1.7: Settings > Mesh analyzer. One server-wide switch, off until turned on.

import { useEffect, useState } from 'react';

import { cn } from '../lib/utils';
import {
  analyzerSwitchEpoch,
  noteAnalyzerSwitchRead,
  readAnalyzerLookups,
  onAnalyzerSwitch,
  onAnalyzerSwitchWord,
  setAnalyzerLookups,
} from './chat/meshHeard';
import { AnalyzerLink } from './AnalyzerLink';
import { ANALYZER_URL } from './networkApi';
import { SwitchRow } from './ui/SwitchRow';

const NOTE = 'text-xs leading-snug text-muted-foreground';

export function AnalyzerSettings({ className }: { className?: string }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let followed = false; // a word heard since this read started is newer than its answer
    const follow = (on: boolean) => {
      followed = true;
      setEnabled(on);
    };
    // Changed on another page: the toggle follows. A fresh word after a reconnect
    // counts too, changed or not: this read may have started before the socket went down.
    const stop = onAnalyzerSwitch(follow);
    const stopWord = onAnalyzerSwitchWord(follow);
    const epoch = analyzerSwitchEpoch();
    readAnalyzerLookups()
      .then(({ on, newest }) => {
        noteAnalyzerSwitchRead(on, epoch);
        // The newest word by its revision wins over an older one heard meanwhile.
        if (live && (newest || !followed)) setEnabled(on);
      })
      .catch(() => live && !followed && setError('Could not read the setting from the server.'));
    return () => {
      live = false;
      stop();
      stopWord();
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
        packet’s short hash (a node page or search: the node’s key or the name searched) and this
        server’s IP address; it only reads, and nothing from the radio is sent anywhere. With
        lookups on, the automatic resend waits for the first answer and skips a message the mesh
        already heard, and Resend is offered only when neither an echo nor the analyzer heard it.
      </p>
      {/* 1.2.0: a full-size link, shown only while lookups are on */}
      {enabled ? (
        <AnalyzerLink href={ANALYZER_URL} testId="othex-analyzer-home">
          Open the mesh analyzer
        </AnalyzerLink>
      ) : (
        <p className={NOTE}>Analyzer: {ANALYZER_URL.replace(/^https?:\/\//, '')}</p>
      )}
      {error ? (
        <p role="alert" className={cn(NOTE, 'text-destructive')}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
