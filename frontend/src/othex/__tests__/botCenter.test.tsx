import { describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';

import type { BotSettings, BotStatus, CommandInfo, MeshContact } from '../bot/api';
import {
  botChecklist,
  channelId,
  commandsOn,
  inText,
  keysDirty,
  pathLabel,
  quietSummary,
  rebaseDraft,
  rebaseEdit,
  savedSummary,
  utf8Bytes,
} from '../bot/state';
import { mergeById } from '../bot/ActivityPanel';
import type { LogEntry } from '../bot/api';
import { ContactPicker, rawKeyProblem, searchContacts } from '../bot/ContactPicker';
import { chipScrollLeft, hasMoreRight, JumpNav } from '../bot/JumpNav';
import { encodeQr, qrPath } from '../bot/qr';
import { maskedLink } from '../bot/PrivateChannel';
import { Section, SectionGroup } from '../ui';

const NOW = 1_800_000_000;
const ADA = 'a1'.repeat(32);
const BOB = 'b2'.repeat(32);
const CHAN = '0123456789ABCDEF0123456789ABCDEF';

function settings(over: Partial<BotSettings> = {}): BotSettings {
  return {
    enabled: true,
    dm_enabled: true,
    dm_open: false,
    commands: { ping: true, help: true, ask: false },
    channels: {},
    dm_allow: [ADA],
    name_allow_enabled: false,
    name_allow: [],
    ban_keys: [],
    ban_names: [],
    admins: [],
    limits: {
      global_seconds: 10,
      per_user_seconds: 30,
      per_channel_seconds: 15,
      tx_spacing_seconds: 1,
      tx_delay_ms: 250,
      cooldown_queue_seconds: 5,
      llm_user_daily: 10,
      llm_global_daily: 100,
    },
    quiet: { enabled: false, start: '22:00', end: '07:00' },
    timezone: 'America/New_York',
    llm: {
      model: 'flash',
      max_tokens: 1000,
      answer_max_chars: 135,
      timeout_seconds: 20,
      price_in_per_m: 0,
      price_out_per_m: 0,
      disable_thinking: false,
      operator_name: '',
    },
    weather_units: 'imperial',
    private_channel: { name: 'acme-bot', key_hex: '' },
    max_age_seconds: 600,
    onboarding: { text: '', first_contact: false },
    label: 'Othex bot',
    old_labels: [],
    paused: false,
    paused_until: 0,
    ...over,
  };
}

function status(over: Partial<BotStatus> = {}): BotStatus {
  return {
    read_only: false,
    bots_disabled: null,
    radio_name: 'Acme Base',
    llm_url: 'https://llm.example/v1',
    key_file: { status: 'missing', source: 'none', env_name: 'BOT_KEY_FILE' },
    limits: { max_bytes: 155, max_parts: 3 },
    private_channel: { name: 'acme-bot', key_hex: '', link: '', qr: null, qr_note: '' },
    will_reply: true,
    now: NOW,
    ...over,
  };
}

describe('bot effective-state checklist', () => {
  it('answers when nothing blocks', () => {
    const c = botChecklist(settings(), status());
    expect(c.state).toBe('answering');
    expect(c.title).toBe('Answering');
    expect(c.blocking).toEqual([]);
    expect(c.items.map((i) => i.id)).toEqual([
      'server',
      'master',
      'listen-only',
      'paused',
      'protected',
      'quiet',
      'key',
      'channels',
    ]);
  });

  it('lists every reason when off, server first', () => {
    const c = botChecklist(
      settings({ enabled: false, dm_enabled: false }),
      status({
        bots_disabled: 'env',
        read_only: true,
        quiet: { active: true, next_change_at: NOW + 3600, next_quiet: false },
      })
    );
    expect(c.state).toBe('not-answering');
    expect(c.title).toBe('Off');
    expect(c.tone).toBe('off');
    expect(c.blocking.map((i) => i.id)).toEqual([
      'server',
      'master',
      'listen-only',
      'quiet',
      'channels',
    ]);
    expect(c.headline).toMatch(/switched off on the server/);
  });

  it('a missing key only limits ask, and only when ask is on', () => {
    expect(botChecklist(settings(), status()).state).toBe('answering');
    const c = botChecklist(settings({ commands: { ping: true, ask: true } }), status());
    expect(c.state).toBe('limited');
    expect(c.title).toBe('Answering, with limits');
    expect(c.blocking).toHaveLength(1);
    expect(c.blocking[0]).toMatchObject({ id: 'key', blocks: 'some' });
  });

  it('protected radio blocks some channels, or all when nothing else is left', () => {
    const chans = { [CHAN]: { enabled: true, limit_seconds: null } };
    const some = botChecklist(
      settings({ channels: chans }),
      status({ channels_off_radio: [CHAN] })
    );
    expect(some.blocking[0]).toMatchObject({ id: 'protected', blocks: 'some' });
    const all = botChecklist(
      settings({ channels: chans, dm_enabled: false }),
      status({ channels_off_radio: [CHAN] })
    );
    expect(all.state).toBe('not-answering');
  });

  it('a timed pause says when it ends', () => {
    const c = botChecklist(
      settings(),
      status({ paused: { active: true, until: NOW + 1800, reason: '' } })
    );
    expect(c.state).toBe('not-answering');
    expect(c.blocking[0].id).toBe('paused');
    expect(c.blocking[0].detail).toMatch(/in 30 min/);
  });

  it('quiet summary and the saved summary read plainly', () => {
    const s = settings({ quiet: { enabled: true, start: '22:00', end: '07:00' } });
    expect(
      quietSummary(
        s,
        status({ quiet: { active: false, next_change_at: NOW + 3 * 3600, next_quiet: true } })
      )
    ).toBe('Quiet 22:00-07:00, starts in 3 h');
    expect(
      quietSummary(
        s,
        status({ quiet: { active: true, next_change_at: NOW + 25 * 60, next_quiet: false } })
      )
    ).toBe('Quiet 22:00-07:00, quiet now, ends in 25 min');
    expect(quietSummary(settings(), status())).toBe('Quiet hours off');
    expect(inText(30)).toBe('in under a minute');
    expect(savedSummary(settings({ enabled: false }))).toBe(
      'master off · 0 channels · DM allow-list · 2 commands on'
    );
  });

  it('counts every command on, a group by its one switch', () => {
    const cmd = (name: string, group: string | null = null): CommandInfo => ({
      name,
      usage: name,
      help: '',
      who: 'all',
      budget: 135,
      default_on: false,
      aliases: [],
      dm_only: false,
      needs_prefix: group !== null,
      group,
    });
    const registry = [
      cmd('ping'),
      cmd('help'),
      cmd('ask'),
      cmd('games', 'games'),
      cmd('bj', 'games'),
      cmd('mines', 'games'),
    ];
    const s = settings({ commands: { ping: true, help: true, ask: false, games: true } });
    expect(commandsOn(s, registry)).toBe(5);
    expect(commandsOn(s)).toBe(3); // no registry yet: the switches
    expect(savedSummary(s, registry)).toBe(
      'master on · 0 channels · DM allow-list · 5 commands on'
    );
    expect(commandsOn(settings({ commands: { ping: true, games: false } }), registry)).toBe(1);
  });
});

describe('bot drafts', () => {
  it('rebase keeps edits and takes new saved values for untouched fields', () => {
    const old = settings();
    const draft = { ...old, limits: { ...old.limits, global_seconds: 42 } };
    const fresh = {
      ...old,
      dm_open: true,
      limits: { ...old.limits, per_user_seconds: 99 },
    };
    const out = rebaseDraft(old, fresh, draft);
    expect(out.dm_open).toBe(true);
    expect(out.limits.global_seconds).toBe(42);
    expect(out.limits.per_user_seconds).toBe(99);
    expect(keysDirty(fresh, out, ['limits'])).toBe(true);
    expect(keysDirty(fresh, out, ['quiet', 'llm'])).toBe(false);
    expect(rebaseDraft(old, fresh, old)).toBe(fresh);
  });
});

describe('bot edge cases', () => {
  it('is not off while own radios can message it', () => {
    const only = botChecklist(settings({ dm_enabled: false }), status({ own_radios: 1 }));
    expect(only.state).toBe('answering');
    expect(only.items.find((i) => i.id === 'channels')?.detail).toMatch(
      /from your own radios are answered/
    );
  });

  it('direct messages count only when someone may get one', () => {
    const nobody = botChecklist(settings({ dm_allow: [] }), status());
    expect(nobody.state).toBe('not-answering');
    expect(nobody.title).toBe('Off');
    expect(nobody.items.find((i) => i.id === 'channels')?.detail).toMatch(
      /no one may get a direct message/
    );
    expect(botChecklist(settings({ dm_allow: [], dm_open: true }), status()).state).toBe(
      'answering'
    );
    expect(botChecklist(settings({ dm_allow: [], admins: [BOB] }), status()).state).toBe(
      'answering'
    );
    const chan = settings({
      dm_allow: [],
      channels: { [CHAN]: { enabled: true, limit_seconds: null } },
    });
    const c = botChecklist(chan, status());
    expect(c.state).toBe('answering');
    expect(c.items.find((i) => i.id === 'channels')?.detail).toBe(
      '1 channel and no one allowed by direct message.'
    );
  });

  it('an edited field keeps the base it was made on until saved or undone', () => {
    const old = settings();
    const draft = { ...old, limits: { ...old.limits, global_seconds: 20 } };
    const fresh = {
      ...old,
      weather_units: 'metric' as const,
      limits: { ...old.limits, global_seconds: 40, per_user_seconds: 90 },
    };
    const out = rebaseEdit(old, fresh, draft, old, fresh);
    expect(out.draft.limits.global_seconds).toBe(20); // mine
    expect(out.base.limits.global_seconds).toBe(10); // still the value it was made on
    expect(out.draft.limits.per_user_seconds).toBe(90);
    expect(out.base.limits.per_user_seconds).toBe(90);
    expect(out.draft.weather_units).toBe('metric');
    expect(out.base.weather_units).toBe('metric');
    // Typing the new saved value makes it clean again.
    const same = { ...draft, limits: { ...draft.limits, global_seconds: 40 } };
    expect(rebaseEdit(old, fresh, same, old, fresh).base.limits.global_seconds).toBe(40);
  });

  it('a channel removed elsewhere drops unless edited here, then it keeps its old base', () => {
    const A = 'AA'.repeat(16);
    const B = 'BB'.repeat(16);
    const old = settings({ channels: { [A]: { enabled: true, limit_seconds: null } } });
    const fresh = settings({ channels: { [B]: { enabled: true, limit_seconds: null } } });
    expect(rebaseEdit(old, fresh, old, old, fresh).draft.channels).toEqual(fresh.channels);
    const edited = settings({ channels: { [A]: { enabled: true, limit_seconds: 60 } } });
    const out = rebaseEdit(old, fresh, edited, old, fresh);
    expect(out.draft.channels[A].limit_seconds).toBe(60);
    expect(out.base.channels[A]).toEqual(old.channels[A]);
    expect(out.draft.channels[B]).toEqual(fresh.channels[B]);
  });

  it('conflict labels name a channel and never show its key', () => {
    const label = pathLabel(`channels.${CHAN}`, (k) => (k === CHAN ? 'acme-bot' : null));
    expect(label).toBe('Channel: acme-bot');
    expect(pathLabel(`channels.${CHAN}`)).not.toContain(CHAN.slice(0, 6));
    expect(pathLabel('limits.global_seconds')).toBe('Limit: global seconds');
  });

  it('channel ids match the server and name lengths count bytes', () => {
    expect(channelId(CHAN)).toBe('223e0a16'); // first 8 hex of SHA-256, as on the server
    expect(channelId(CHAN.toLowerCase())).toBe('223e0a16');
    expect(utf8Bytes('é'.repeat(16))).toBe(32);
    expect(utf8Bytes('acme-bot')).toBe(8);
  });

  it('activity pages merge by id, newest first', () => {
    const e = (id: number) => ({ id, kind: 'answered' }) as unknown as LogEntry;
    const out = mergeById([e(5), e(4), e(3)], [e(4), e(6), e(2)]);
    expect(out.map((x) => x.id)).toEqual([6, 5, 4, 3, 2]);
  });
});

const CONTACTS: MeshContact[] = [
  { public_key: ADA, name: 'Ada', type: 1, last_seen: NOW - 60 } as MeshContact,
  { public_key: BOB, name: 'Bob at Hilltop', type: 2, last_seen: NOW } as MeshContact,
];

function Picker({
  fullKeyOnly,
  onChange,
}: {
  fullKeyOnly?: boolean;
  onChange?: (v: string[]) => void;
}) {
  const [values, setValues] = useState<string[]>([]);
  return (
    <ContactPicker
      label="Add an admin"
      values={values}
      contacts={CONTACTS}
      fullKeyOnly={fullKeyOnly}
      onChange={(v) => {
        setValues(v);
        onChange?.(v);
      }}
    />
  );
}

describe('contact chip picker', () => {
  it('searches by name or key start, newest first, without picked ones', () => {
    expect(searchContacts('a', CONTACTS).map((c) => c.name)).toEqual(['Bob at Hilltop', 'Ada']);
    expect(searchContacts('b2b2', CONTACTS).map((c) => c.name)).toEqual(['Bob at Hilltop']);
    expect(searchContacts('a', CONTACTS, [BOB.slice(0, 12)]).map((c) => c.name)).toEqual(['Ada']);
    expect(searchContacts('  ', CONTACTS)).toEqual([]);
  });

  it('words raw key problems plainly', () => {
    expect(rawKeyProblem('abc')).toMatch(/12 to 64/);
    expect(rawKeyProblem('zz')).toMatch(/at least 12/);
    expect(rawKeyProblem('ab'.repeat(6))).toBeNull();
    expect(rawKeyProblem('ab'.repeat(6), true)).toBe(
      'Admins need the full 64-character public key.'
    );
    expect(rawKeyProblem(ADA, true)).toBeNull();
  });

  it('picks a contact by name, shows a chip with the short key, and removes it', () => {
    const onChange = vi.fn();
    render(<Picker fullKeyOnly onChange={onChange} />);
    const box = screen.getByRole('combobox', { name: 'Add an admin' });
    fireEvent.change(box, { target: { value: 'hill' } });
    const list = screen.getByRole('listbox');
    expect(within(list).getAllByRole('option')).toHaveLength(1);
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(onChange).toHaveBeenLastCalledWith([BOB]);
    const chip = screen.getByTestId('picker-chip');
    expect(chip).toHaveTextContent('Bob at Hilltop');
    expect(chip).toHaveTextContent(BOB.slice(0, 8));
    fireEvent.click(
      screen.getByRole('button', { name: `Remove Bob at Hilltop ${BOB.slice(0, 8)}` })
    );
    expect(onChange).toHaveBeenLastCalledWith([]);
    expect(screen.queryByTestId('picker-chip')).toBeNull();
  });

  it('refuses a short raw key for admins and duplicates', () => {
    const onChange = vi.fn();
    render(<Picker fullKeyOnly onChange={onChange} />);
    const box = screen.getByRole('combobox', { name: 'Add an admin' });
    fireEvent.change(box, { target: { value: 'cdcdcdcdcdcdcd' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Admins need the full 64-character public key.'
    );
    expect(onChange).not.toHaveBeenCalled();

    const raw = 'cd'.repeat(32);
    fireEvent.change(box, { target: { value: raw.toUpperCase() } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(onChange).toHaveBeenLastCalledWith([raw]);
    expect(screen.getByTestId('picker-chip')).toHaveTextContent('Unknown node');

    fireEvent.change(box, { target: { value: raw } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Already in the list.');
  });
});

function Jumpy() {
  const [openId, setOpenId] = useState<string | null>(null);
  const items = [
    { id: 'rules', label: 'Rules' },
    { id: 'limits', label: 'Limits' },
  ];
  return (
    <>
      <JumpNav items={items} openId={openId} onJump={setOpenId} />
      <SectionGroup openId={openId} onOpenChange={setOpenId}>
        <Section id="rules" title="Rules" summary="2 channels">
          <p>Rules body</p>
        </Section>
        <Section id="limits" title="Limits" summary="Gap 10 s">
          <p>Limits body</p>
        </Section>
      </SectionGroup>
    </>
  );
}

describe('jump nav', () => {
  it('shows a continuation cue only while chips hide on the right', () => {
    expect(hasMoreRight({ scrollLeft: 0, clientWidth: 320, scrollWidth: 640 })).toBe(true);
    expect(hasMoreRight({ scrollLeft: 320, clientWidth: 320, scrollWidth: 640 })).toBe(false);
    expect(hasMoreRight({ scrollLeft: 0, clientWidth: 640, scrollWidth: 640 })).toBe(false);
  });

  it('centers the current chip sideways, within the row', () => {
    const row = { clientWidth: 300, scrollWidth: 900 };
    expect(chipScrollLeft(row, { offsetLeft: 500, offsetWidth: 100 })).toBe(400);
    expect(chipScrollLeft(row, { offsetLeft: 20, offsetWidth: 80 })).toBe(0);
    expect(chipScrollLeft(row, { offsetLeft: 850, offsetWidth: 50 })).toBe(600);
  });

  it('scrolls the row to the chip it marks current, and shows the cue when it overflows', () => {
    const scrollTo = vi.fn();
    const proto = HTMLElement.prototype as unknown as Record<string, unknown>;
    const had = Object.getOwnPropertyDescriptor(proto, 'scrollTo');
    const widths = {
      scrollWidth: Object.getOwnPropertyDescriptor(Element.prototype, 'scrollWidth'),
      clientWidth: Object.getOwnPropertyDescriptor(Element.prototype, 'clientWidth'),
    };
    proto.scrollTo = scrollTo;
    Object.defineProperty(Element.prototype, 'scrollWidth', { configurable: true, get: () => 600 });
    Object.defineProperty(Element.prototype, 'clientWidth', { configurable: true, get: () => 300 });
    try {
      render(<Jumpy />);
      expect(screen.getByTestId('bot-jump-more')).toBeInTheDocument();
      const nav = screen.getByRole('navigation', { name: 'Jump to a section' });
      fireEvent.click(within(nav).getByRole('button', { name: 'Limits' }));
      expect(scrollTo).toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }));
    } finally {
      if (had) Object.defineProperty(proto, 'scrollTo', had);
      else delete proto.scrollTo;
      for (const [k, d] of Object.entries(widths)) {
        if (d) Object.defineProperty(Element.prototype, k, d);
      }
    }
  });

  it('opens the tapped section, closes the others and marks the chip current', () => {
    render(<Jumpy />);
    const nav = screen.getByRole('navigation', { name: 'Jump to a section' });
    expect(screen.queryByText('Rules body')).toBeNull();
    fireEvent.click(within(nav).getByRole('button', { name: 'Limits' }));
    expect(screen.getByText('Limits body')).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: 'Limits' })).toHaveAttribute(
      'aria-current',
      'true'
    );
    fireEvent.click(within(nav).getByRole('button', { name: 'Rules' }));
    expect(screen.getByText('Rules body')).toBeInTheDocument();
    expect(screen.queryByText('Limits body')).toBeNull();
    expect(within(nav).getByRole('button', { name: 'Limits' })).not.toHaveAttribute('aria-current');
  });
});

describe('private channel QR', () => {
  it('encodes deterministic, sized codes and masks the secret in the link', () => {
    const link = `meshcore://channel/add?name=acme-bot&secret=${'ab'.repeat(16)}`;
    const a = encodeQr(link);
    const b = encodeQr(link);
    expect(a.version).toBeGreaterThanOrEqual(1);
    expect(a.version).toBeLessThanOrEqual(10);
    expect(a.size).toBe(17 + 4 * a.version);
    expect(a.mask).toBeGreaterThanOrEqual(0);
    expect(a.mask).toBeLessThan(8);
    expect(qrPath(a)).toBe(qrPath(b));
    expect(maskedLink(link)).toBe('meshcore://channel/add?name=acme-bot&secret=••••••••');
    expect(() => encodeQr('x'.repeat(400))).toThrow();
  });
});
