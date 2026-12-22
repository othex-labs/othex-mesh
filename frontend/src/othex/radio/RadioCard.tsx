import type { ReactNode } from 'react';

import type { OthexRadio } from '../radioChoice';
import { ToneDot, type Tone } from '../ui';
import { ago, batteryText } from './radioFacts';

/** Card facts the server adds to each radio in GET /othex/radios. */
export interface RadioCardFacts {
  ready?: boolean;
  sync?: { stage: string; done: number | null; total: number | null } | null;
  model?: string | null;
  firmware?: string | null;
  battery_mv?: number | null;
  slots_used?: number | null;
  slots_total?: number | null;
  contacts_used?: number | null;
  contacts_max?: number | null;
  /** a packet heard on this connection (never the connect time) */
  last_packet?: number | null;
}

export type CardRadio = OthexRadio & RadioCardFacts;

const STAGE: Record<string, string> = {
  slots: 'reading slots',
  contacts: 'reading contacts',
  queue: 'reading waiting messages',
  setup: 'reading the radio',
};

/** Pure: the card's first line and its tone. */
export function radioCardState(
  r: CardRadio,
  now = Date.now() / 1000
): { text: string; tone: Tone } {
  if (r.online && r.ready === false) {
    const sync = r.sync;
    const stage = sync ? (STAGE[sync.stage] ?? `reading ${sync.stage}`) : 'reading the radio';
    const progress = sync?.total ? ` ${sync.done ?? 0}/${sync.total}` : '';
    return { text: `Starting (${stage}${progress})`, tone: 'warn' };
  }
  if (r.online) {
    return {
      text: r.last_packet
        ? `Link up · last packet ${ago(r.last_packet, now)}`
        : 'Link up · no packets yet',
      tone: 'ok',
    };
  }
  if (!r.enabled) return { text: 'Paused', tone: 'off' };
  if (r.connecting) return { text: 'Connecting...', tone: 'warn' };
  return {
    text: r.last_seen ? `Offline · last heard ${ago(r.last_seen, now)}` : 'Offline',
    tone: 'off',
  };
}

function of(used: number | null | undefined, total: number | null | undefined): string | null {
  if (used == null && total == null) return null;
  return `${used ?? '?'} of ${total ?? '?'}`;
}

/** Pure: the small facts under the state line (only what is known). */
export function radioCardFacts(r: CardRadio): { label: string; value: string }[] {
  const facts: { label: string; value: string }[] = [];
  if (r.battery_mv) facts.push({ label: 'Battery', value: batteryText(r.battery_mv) });
  const fw = [r.model, r.firmware].filter(Boolean).join(' · ');
  if (fw) facts.push({ label: 'Firmware', value: fw });
  const slots = of(r.slots_used, r.slots_total);
  if (slots) facts.push({ label: 'Channel slots', value: slots });
  const contacts = of(r.contacts_used, r.contacts_max);
  if (contacts) facts.push({ label: 'Contacts', value: contacts });
  return facts;
}

/** Othex: one radio as a card: state line first, then its facts, then actions. */
export function RadioCard({
  radio,
  where,
  children,
  stale,
}: {
  radio: CardRadio;
  where: string;
  /** key, notes and actions below the facts */
  children?: ReactNode;
  stale?: boolean;
}) {
  const state = radioCardState(radio);
  const facts = radioCardFacts(radio);
  return (
    <li className="rounded-[10px] bg-card px-4 py-3" data-testid="othex-radio-card">
      <div className="flex items-center gap-3">
        <ToneDot tone={stale ? 'off' : state.tone} />
        <span className="min-w-0 flex-1 truncate text-base text-foreground">{radio.label}</span>
        {/* 1.2.0: its own badge, so a long name never cuts it off */}
        {radio.is_primary && (
          <span
            className="inline-flex h-5 shrink-0 items-center rounded-full bg-surface-2 px-2 text-xs text-muted-foreground"
            data-testid="othex-radio-main-badge"
          >
            main
          </span>
        )}
      </div>
      <p className="mt-1 text-sm text-foreground" data-testid="othex-radio-card-state">
        {state.text}
      </p>
      {facts.length > 0 && (
        <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
          {facts.map((f) => (
            <div key={f.label} className="min-w-0">
              <dt className="text-xs text-muted-foreground">{f.label}</dt>
              <dd className="text-sm text-foreground [overflow-wrap:anywhere]">{f.value}</dd>
            </div>
          ))}
        </dl>
      )}
      <p className="mt-2 text-xs text-muted-foreground [overflow-wrap:anywhere]">{where}</p>
      {children}
    </li>
  );
}

/** A grey placeholder card while the list loads. */
export function RadioCardSkeleton() {
  return (
    <li className="animate-pulse space-y-2 rounded-[10px] bg-card px-4 py-3" aria-hidden="true">
      <div className="h-4 w-1/3 rounded bg-muted" />
      <div className="h-3 w-1/2 rounded bg-muted" />
      <div className="grid grid-cols-4 gap-3">
        <div className="h-6 rounded bg-muted" />
        <div className="h-6 rounded bg-muted" />
        <div className="h-6 rounded bg-muted" />
        <div className="h-6 rounded bg-muted" />
      </div>
    </li>
  );
}
