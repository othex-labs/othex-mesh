import { useState } from 'react';

import { cn } from '@/lib/utils';

import { FieldRow, StatusPill, SwitchRow, TONE_DOT } from '../ui';
import {
  botApi,
  decisionLabel,
  friendlyError,
  type BotSettings,
  type BotStatus,
  type TestModelResult,
  type TestResult,
} from './api';

const KEEP = 8;

interface Run {
  id: number;
  text: string;
  sender: string;
  where: string;
  draft: boolean;
  llm: boolean;
  result: TestResult | null;
  error: string | null;
}

export interface ChannelChoice {
  key: string;
  name: string;
}

const inputClass =
  'min-h-[44px] w-full rounded-[10px] bg-muted px-3 py-2 text-base text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:text-sm';

/** A thin bar: how full one message part is. */
export function ByteMeter({ used, max }: { used: number; max: number }) {
  const ratio = used / Math.max(1, max);
  const pct = Math.min(100, Math.round(ratio * 100));
  const tone = ratio > 1 ? 'off' : ratio >= 0.9 ? 'warn' : 'info';
  return (
    <div className="flex items-center gap-2" data-testid="byte-meter">
      <div
        role="meter"
        aria-label="Bytes used in this part"
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={used}
        className="h-1.5 w-24 overflow-hidden rounded-full bg-muted"
      >
        <div className={cn('h-full rounded-full', TONE_DOT[tone])} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs tabular-nums text-muted-foreground">
        {used} of {max} bytes
      </span>
    </div>
  );
}

function Bubbles({ run, maxBytes }: { run: Run; maxBytes: number }) {
  const r = run.result;
  return (
    <li className="flex flex-col gap-1.5" data-testid="test-run">
      <div className="flex flex-col items-end gap-1">
        <p className="max-w-[85%] break-words rounded-[10px] bg-primary/25 px-3 py-2 text-sm text-foreground">
          {run.text}
        </p>
        <p className="text-xs text-muted-foreground">
          {run.sender} · {run.where}
        </p>
      </div>
      {run.error ? (
        <p className="max-w-[85%] rounded-[10px] bg-muted px-3 py-2 text-sm text-muted-foreground">
          {run.error}
        </p>
      ) : r ? (
        <div className="flex flex-col items-start gap-1" data-testid="test-result">
          {r.parts.length > 0 ? (
            r.parts.map((p, i) => (
              <div key={i} className="flex max-w-[85%] flex-col gap-1">
                <p className="break-words rounded-[10px] bg-muted px-3 py-2 text-sm text-foreground">
                  {p.text}
                </p>
                <ByteMeter used={p.bytes + r.prefix_bytes} max={maxBytes} />
              </div>
            ))
          ) : (
            <p className="max-w-[85%] rounded-[10px] bg-muted px-3 py-2 text-sm text-muted-foreground">
              No reply.
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            <StatusPill tone="info">Test · not sent</StatusPill>
            {run.draft ? <StatusPill tone="warn">Unsaved settings</StatusPill> : null}
            {run.llm ? <StatusPill tone="info">LLM on this run</StatusPill> : null}
          </div>
          <p className="text-xs text-muted-foreground">
            {decisionLabel(r.decision)}
            {r.reason ? `: ${r.reason}` : ''}. Not sent.
          </p>
          {r.rule ? (
            <p className="text-xs text-muted-foreground">
              Rule: <span className="text-foreground">{r.rule}</span>
            </p>
          ) : null}
          {r.limit ? (
            <p className="text-xs text-muted-foreground">
              Limits: <span className="text-foreground">{r.limit}</span>
            </p>
          ) : null}
          {r.note ? <p className="text-xs text-muted-foreground">{r.note}</p> : null}
          {r.llm ? (
            <p className="text-xs text-muted-foreground">
              LLM: {r.llm.ok ? 'answered' : `no answer (${r.llm.error})`}, {r.llm.tokens_in} in /{' '}
              {r.llm.tokens_out} out
              {r.llm.lookup?.length ? `. Lookups: ${r.llm.lookup.join(', ')}` : ''}
              {r.llm.fallback === 'lookup' ? '. Would use the best lookup result' : ''}
              {r.llm.tools === 'rejected' ? '. Model refused tools; pre-search only' : ''}
            </p>
          ) : null}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">Checking…</p>
      )}
    </li>
  );
}

/**
 * Othex bot: the test console as a chat. Nothing is ever sent from here. With
 * unsaved changes it can run on them (the draft simulation); the LLM is only
 * called when "Use the LLM" is on, and that switch turns itself off after each run.
 */
export function TestPanel({
  status,
  draft,
  draftDirty,
  channels,
}: {
  status: BotStatus;
  /** The page's unsaved settings (sent only when "Try my unsaved changes" is on). */
  draft: BotSettings;
  draftDirty: boolean;
  channels: ChannelChoice[];
}) {
  const [text, setText] = useState('ping');
  const [sender, setSender] = useState('Ada');
  const [senderKey, setSenderKey] = useState('');
  const [where, setWhere] = useState('dm');
  const [hops, setHops] = useState('2');
  const [snr, setSnr] = useState('6.5');
  const [useLlm, setUseLlm] = useState(false);
  const [useDraft, setUseDraft] = useState(true);
  const [more, setMore] = useState(false);
  const [runs, setRuns] = useState<Run[]>([]);
  const [busy, setBusy] = useState(false);
  const [modelCheck, setModelCheck] = useState<TestModelResult | null>(null);
  const [modelError, setModelError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const model = draft.llm.model.trim();

  const testModel = async () => {
    setChecking(true);
    setModelCheck(null);
    setModelError(null);
    try {
      setModelCheck(await botApi.testModel(model));
    } catch (err) {
      setModelError(friendlyError(err));
    } finally {
      setChecking(false);
    }
  };

  const whereName =
    where === 'dm' ? 'Direct message' : (channels.find((c) => c.key === where)?.name ?? where);

  const run = async () => {
    const id = Date.now();
    const withDraft = draftDirty && useDraft;
    const entry: Run = {
      id,
      text,
      sender: sender || 'Test User',
      where: whereName,
      draft: withDraft,
      llm: useLlm,
      result: null,
      error: null,
    };
    setRuns((prev) => [entry, ...prev].slice(0, KEEP));
    setBusy(true);
    const num = (v: string) => (v.trim() === '' || Number.isNaN(Number(v)) ? null : Number(v));
    try {
      const { private_channel: _pc, ...settings } = draft;
      const res = await botApi.test({
        text,
        sender: sender || 'Test User',
        sender_key: senderKey.trim() || undefined,
        channel: where === 'dm' ? '' : where,
        use_llm: useLlm,
        hops: num(hops),
        snr: num(snr),
        ...(withDraft ? { settings } : {}),
      });
      setRuns((prev) => prev.map((r) => (r.id === id ? { ...r, result: res } : r)));
    } catch (err) {
      setRuns((prev) => prev.map((r) => (r.id === id ? { ...r, error: friendlyError(err) } : r)));
    } finally {
      setBusy(false);
      // LLM use is opt-in per run.
      setUseLlm(false);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-muted-foreground">
        Shows what the bot would reply. Nothing is ever sent from here.
      </p>
      {runs.length > 0 ? (
        <ol className="flex flex-col gap-4" aria-label="Test replies, newest first">
          {runs.map((r) => (
            <Bubbles key={r.id} run={r} maxBytes={status.limits.max_bytes} />
          ))}
        </ol>
      ) : null}
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim() && !busy) void run();
        }}
      >
        <input
          aria-label="Test message"
          value={text}
          maxLength={500}
          onChange={(e) => setText(e.target.value)}
          className={inputClass}
          placeholder="ping, help, whois Hilltop…"
        />
        <button
          type="submit"
          disabled={busy || !text.trim()}
          className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          Try it
        </button>
      </form>
      <p className="text-xs text-muted-foreground">
        From {sender || 'Test User'} · {whereName}
        {hops.trim() ? ` · ${hops} hops` : ''}
      </p>
      {draftDirty ? (
        <SwitchRow
          name="Try my unsaved changes"
          hint="Runs this test on the settings you have not saved yet."
          checked={useDraft}
          onCheckedChange={setUseDraft}
        />
      ) : null}
      <SwitchRow
        name="Use the LLM for the next run"
        hint={
          status.key_file.status === 'found'
            ? 'Calls the LLM for ask once, then turns off. Counts toward today’s totals.'
            : 'The key file is missing, so ask answers with its fallback.'
        }
        checked={useLlm}
        onCheckedChange={setUseLlm}
      />
      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            disabled={checking || !model}
            onClick={() => void testModel()}
            className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-4 text-sm text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          >
            {checking ? 'Testing…' : 'Test model'}
          </button>
          <span className="break-all font-mono text-xs text-muted-foreground">{model}</span>
        </div>
        <p className="text-xs text-muted-foreground">
          One short call to the model in the LLM section, saved or not. Nothing is sent on the radio
          and no ask quota is used.
        </p>
        <div aria-live="polite" data-testid="model-check">
          {modelCheck ? (
            <p className="flex items-center gap-2 text-sm text-foreground">
              <StatusPill tone={modelCheck.ok ? 'ok' : 'warn'}>
                {modelCheck.ok ? 'OK' : 'Failed'}
              </StatusPill>
              <span className="break-words text-muted-foreground">
                {modelCheck.ok ? modelCheck.model : modelCheck.message}
              </span>
            </p>
          ) : modelError ? (
            <p className="text-sm text-muted-foreground">{modelError}</p>
          ) : null}
        </div>
      </div>
      <button
        type="button"
        aria-expanded={more}
        onClick={() => setMore((m) => !m)}
        className="min-h-[44px] self-start rounded-[10px] px-1 text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {more ? 'Fewer options' : 'Sender, place and signal'}
      </button>
      {more ? (
        <div className="grid gap-x-4 md:grid-cols-2">
          <FieldRow label="From (name)" htmlFor="bot-test-sender">
            <input
              id="bot-test-sender"
              value={sender}
              maxLength={40}
              onChange={(e) => setSender(e.target.value)}
              className={inputClass}
            />
          </FieldRow>
          <FieldRow label="From (public key)" hint="Optional." htmlFor="bot-test-key">
            <input
              id="bot-test-key"
              value={senderKey}
              maxLength={64}
              onChange={(e) => setSenderKey(e.target.value)}
              className={cn(inputClass, 'font-mono')}
            />
          </FieldRow>
          <FieldRow label="Where" htmlFor="bot-test-where">
            <select
              id="bot-test-where"
              value={where}
              onChange={(e) => setWhere(e.target.value)}
              className={inputClass}
            >
              <option value="dm">Direct message</option>
              {channels.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.name}
                </option>
              ))}
            </select>
          </FieldRow>
          <div className="grid grid-cols-2 gap-4">
            <FieldRow label="Hops" htmlFor="bot-test-hops">
              <input
                id="bot-test-hops"
                inputMode="numeric"
                value={hops}
                onChange={(e) => setHops(e.target.value)}
                className={inputClass}
              />
            </FieldRow>
            <FieldRow label="SNR (dB)" htmlFor="bot-test-snr">
              <input
                id="bot-test-snr"
                inputMode="decimal"
                value={snr}
                onChange={(e) => setSnr(e.target.value)}
                className={inputClass}
              />
            </FieldRow>
          </div>
        </div>
      ) : null}
    </div>
  );
}
