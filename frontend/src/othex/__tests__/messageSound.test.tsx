import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { useRef, type ReactNode } from 'react';

import type { Channel, Contact, Message } from '../../types';
import { ChimeGate, chimeFor, mentionsMe, type ChimeInputs } from '../sound/policy';
import {
  DEFAULT_SOUND_PREFS,
  getSoundPrefs,
  resetSoundPrefsCache,
  setSoundMuted,
  setSoundPrefs,
  SOUND_PREFS_KEY,
} from '../sound/prefs';

const chime = vi.hoisted(() => ({
  playChime: vi.fn(() => true),
  soundAvailable: vi.fn(() => true),
}));
vi.mock('../sound/chime', async (importOriginal) => {
  const real = await importOriginal<typeof import('../sound/chime')>();
  return {
    ...real,
    playChime: chime.playChime,
    soundAvailable: chime.soundAvailable,
    installAudioUnlock: vi.fn(),
  };
});

const push = vi.hoisted(() => ({
  state: {
    isSupported: true,
    isSubscribed: false,
    currentSubscriptionId: null as string | null,
    allSubscriptions: [] as { id: string; endpoint: string }[],
    pushConversations: [] as string[],
    loading: false,
    subscribe: vi.fn(async () => 'sub-1'),
    unsubscribe: vi.fn(async () => {}),
  },
}));
vi.mock('../../contexts/PushSubscriptionContext', () => ({
  usePush: () => push.state,
  PushSubscriptionProvider: ({ children }: { children: ReactNode }) => children,
}));

import {
  guardDesktopNotify,
  useMessageAlerts,
  CROSS_TAB_KEY,
  type MessageAlertContext,
} from '../sound/useMessageAlerts';
import { resetRulesSyncForTests, getRulesSyncState, rulesKey } from '../sound/pushSync';
import { ChatSoundToggle } from '../sound/ChatSoundToggle';
import { SoundSettings } from '../sound/SoundSettings';

const MY_NAME = '⚡️Rowan';
const CHANNEL = 'a'.repeat(32);
const DM = 'b'.repeat(64);
const ROOM = 'c'.repeat(64);
const nowSec = () => Math.floor(Date.now() / 1000);

let nextId = 1;
function msg(over: Partial<Message> & { othex_backfill?: boolean } = {}): Message {
  const id = nextId++;
  return {
    id,
    type: 'CHAN',
    conversation_key: CHANNEL,
    text: `Alice: hello ${id}`,
    sender_timestamp: 1_700_000_000 + id,
    received_at: nowSec(),
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Alice',
    channel_name: '#test',
    ...over,
  } as Message;
}

function dm(over: Partial<Message> = {}): Message {
  return msg({ type: 'PRIV', conversation_key: DM, text: 'hi', sender_name: 'Bob', ...over });
}

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
}

beforeEach(() => {
  window.localStorage.clear();
  resetSoundPrefsCache();
  resetRulesSyncForTests();
  chime.playChime.mockClear();
  chime.soundAvailable.mockReturnValue(true);
  setVisibility('visible');
  vi.spyOn(document, 'hasFocus').mockReturnValue(true);
  push.state.isSubscribed = false;
  push.state.currentSubscriptionId = null;
  push.state.allSubscriptions = [];
  push.state.pushConversations = [];
  vi.stubGlobal('Notification', { permission: 'default' });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

// ------------------------------------------------------------------ rules

function inputs(over: Partial<ChimeInputs> = {}): ChimeInputs {
  return {
    prefs: { ...DEFAULT_SOUND_PREFS, muted: [] },
    myName: MY_NAME,
    isRoom: (key) => key === ROOM,
    isChannelMuted: () => false,
    isBlocked: () => false,
    systemAlertCovers: () => false,
    nowMs: Date.now(),
    ...over,
  };
}

describe('which messages chime', () => {
  it('chimes for live channel messages and brighter for DMs and mentions', () => {
    expect(chimeFor(msg(), inputs())).toBe('normal');
    expect(chimeFor(dm(), inputs())).toBe('important');
    expect(chimeFor(msg({ text: 'Alice: @[Rowan] look' }), inputs())).toBe('important');
    expect(chimeFor(msg({ text: 'Alice: @[⚡️Rowan] look' }), inputs())).toBe('important');
  });

  it('stays quiet for history, our own messages and their echoes', () => {
    expect(chimeFor(msg({ othex_backfill: true }), inputs())).toBeNull();
    expect(chimeFor(msg({ received_at: nowSec() - 3600 }), inputs())).toBeNull();
    expect(chimeFor(msg({ outgoing: true }), inputs())).toBeNull();
    expect(chimeFor(dm({ outgoing: true }), inputs())).toBeNull();
    expect(chimeFor(msg({ sender_name: '⚡️rowan', text: '⚡️Rowan: hi' }), inputs())).toBeNull();
  });

  it('follows the mode, the mutes and blocked senders', () => {
    const important = inputs({ prefs: { ...DEFAULT_SOUND_PREFS, mode: 'important', muted: [] } });
    expect(chimeFor(msg(), important)).toBeNull();
    expect(chimeFor(dm(), important)).toBe('important');
    expect(chimeFor(msg({ text: 'x: @[Rowan]' }), important)).toBe('important');

    const muted = inputs({ prefs: { ...DEFAULT_SOUND_PREFS, muted: [`contact-${DM}`] } });
    expect(chimeFor(dm(), muted)).toBeNull();
    expect(chimeFor(msg(), muted)).toBe('normal');

    expect(chimeFor(msg(), inputs({ isChannelMuted: () => true }))).toBeNull();
    expect(chimeFor(msg(), inputs({ isBlocked: () => true }))).toBeNull();
    expect(
      chimeFor(dm(), inputs({ prefs: { ...DEFAULT_SOUND_PREFS, enabled: false, muted: [] } }))
    ).toBeNull();
  });

  it('treats room posts like channel messages', () => {
    const room = dm({ conversation_key: ROOM, sender_key: 'd'.repeat(64), text: 'news' });
    expect(chimeFor(room, inputs())).toBe('normal');
    const important = inputs({ prefs: { ...DEFAULT_SOUND_PREFS, mode: 'important', muted: [] } });
    expect(chimeFor(room, important)).toBeNull();
    expect(chimeFor({ ...room, text: '@[Rowan] see this' }, important)).toBe('important');
  });

  it('stays quiet when a system notification already sounds for it', () => {
    expect(chimeFor(dm(), inputs({ systemAlertCovers: () => true }))).toBeNull();
  });

  it('matches mentions with or without the emoji, and nothing else', () => {
    expect(mentionsMe('@[rowan] hi', MY_NAME)).toBe(true);
    expect(mentionsMe('@[Rowan Two] hi', MY_NAME)).toBe(false);
    expect(mentionsMe('Rowan hi', MY_NAME)).toBe(false);
    expect(mentionsMe('@[Rowan]', null)).toBe(false);
    // the bracket must end the mention, the same rule as the server
    expect(mentionsMe('@[Rowan]West] hi', MY_NAME)).toBe(false);
    expect(mentionsMe('@[Rowan], hi', MY_NAME)).toBe(true);
    expect(mentionsMe('hi @[⚡️Rowan]', MY_NAME)).toBe(true);
  });
});

describe('ChimeGate', () => {
  it('lets each message through once, by id or by content', () => {
    const gate = new ChimeGate();
    const first = msg();
    expect(gate.firstSighting(first)).toBe(true);
    expect(gate.firstSighting({ ...first })).toBe(false);
    // the same packet heard over another path, stored under a new id
    expect(gate.firstSighting({ ...first, id: first.id + 1000 })).toBe(false);
    expect(gate.firstSighting(msg())).toBe(true);
  });

  it('chimes at most once per gap', () => {
    const gate = new ChimeGate(1500);
    expect(gate.take(10_000)).toBe(true);
    expect(gate.take(11_000)).toBe(false);
    expect(gate.take(11_499)).toBe(false);
    expect(gate.take(11_500)).toBe(true);
  });
});

describe('sound settings', () => {
  it('keeps settings on this device and survives bad stored data', () => {
    expect(DEFAULT_SOUND_PREFS.nodeAlerts).toBe(false);
    setSoundPrefs({ mode: 'important', volume: 3, nodeAlerts: true });
    setSoundMuted(`channel-${CHANNEL}`, true);
    resetSoundPrefsCache();
    expect(getSoundPrefs()).toEqual({
      enabled: true,
      mode: 'important',
      volume: 1,
      muted: [`channel-${CHANNEL}`],
      nodeAlerts: true,
    });
    window.localStorage.setItem(SOUND_PREFS_KEY, '{"mode":"loud","muted":"x"');
    resetSoundPrefsCache();
    expect(getSoundPrefs()).toEqual({ ...DEFAULT_SOUND_PREFS, muted: [] });
  });
});

// ------------------------------------------------------------------ the hook

function setup(over: Partial<MessageAlertContext> = {}) {
  const base = { onMessage: vi.fn(), onHealth: vi.fn(), onContactResolved: vi.fn() };
  const hook = renderHook(() => {
    const myNameRef = useRef<string | null>(MY_NAME);
    const blockedKeysRef = useRef<string[]>([]);
    const blockedNamesRef = useRef<string[]>(['Mallory']);
    const channelsRef = useRef<Channel[]>([
      { key: 'e'.repeat(32), name: '#quiet', muted: true } as Channel,
    ]);
    return useMessageAlerts(base, {
      myNameRef,
      blockedKeysRef,
      blockedNamesRef,
      channelsRef,
      contacts: [{ public_key: ROOM, name: 'Room', type: 3 } as Contact],
      isConversationNotificationsEnabled: () => false,
      ...over,
    });
  });
  return { base, handlers: hook.result };
}

describe('useMessageAlerts', () => {
  it('runs core first and chimes once for a live message', () => {
    const { base, handlers } = setup();
    const m = msg();
    act(() => handlers.current.onMessage(m));
    expect(base.onMessage).toHaveBeenCalledWith(m);
    expect(chime.playChime).toHaveBeenCalledTimes(1);
    expect(chime.playChime).toHaveBeenCalledWith('normal', DEFAULT_SOUND_PREFS.volume);
    expect(handlers.current.onHealth).toBe(base.onHealth);
  });

  it('never chimes for history, own sends, blocked or muted senders', () => {
    const { handlers } = setup();
    act(() => {
      handlers.current.onMessage(msg({ othex_backfill: true }));
      handlers.current.onMessage(msg({ outgoing: true }));
      handlers.current.onMessage(msg({ sender_name: MY_NAME }));
      handlers.current.onMessage(msg({ sender_name: 'Mallory' }));
      handlers.current.onMessage(msg({ conversation_key: 'e'.repeat(32) }));
    });
    expect(chime.playChime).not.toHaveBeenCalled();
  });

  it('chimes once for a burst and once per message', () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000_000_000);
    const { handlers } = setup();
    const m = dm();
    act(() => {
      handlers.current.onMessage(m);
      handlers.current.onMessage({ ...m, id: m.id + 500 }); // second radio path
      handlers.current.onMessage(msg());
    });
    expect(chime.playChime).toHaveBeenCalledTimes(1);
    expect(chime.playChime).toHaveBeenCalledWith('important', expect.any(Number));

    now.mockReturnValue(1_000_000_002_000);
    act(() => handlers.current.onMessage(m)); // already chimed for this one
    expect(chime.playChime).toHaveBeenCalledTimes(1);
    act(() => handlers.current.onMessage(msg()));
    expect(chime.playChime).toHaveBeenCalledTimes(2);
  });

  it('follows the mode and the per-conversation mute', () => {
    const { handlers } = setup();
    act(() => void setSoundPrefs({ mode: 'important' }));
    act(() => handlers.current.onMessage(msg()));
    expect(chime.playChime).not.toHaveBeenCalled();
    act(() => void setSoundMuted(`contact-${DM}`, true));
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).not.toHaveBeenCalled();
    act(() => void setSoundPrefs({ mode: 'all', muted: [] }));
    act(() => void setSoundPrefs({ enabled: false }));
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).not.toHaveBeenCalled();
  });

  it('still chimes when the core app fails on the message', () => {
    const { base, handlers } = setup();
    base.onMessage.mockImplementation(() => {
      throw new Error('core');
    });
    expect(() => handlers.current.onMessage(dm())).toThrow('core');
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('two tabs of the app chime once', () => {
    window.localStorage.setItem(CROSS_TAB_KEY, String(Date.now() - 200));
    const { handlers } = setup();
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).not.toHaveBeenCalled();
  });

  it('a background tab still chimes when no system alert covers it', () => {
    vi.useFakeTimers();
    setVisibility('hidden');
    const { handlers } = setup();
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(400));
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('leaves the sound to the push alert while in the background', async () => {
    const fetchMock = vi.fn(async () => new Response('{"mode":"all","muted":0}'));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('Notification', { permission: 'granted' });
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];

    const { handlers } = setup();
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [])));
    expect(fetchMock).toHaveBeenCalledWith(
      './api/othex/alerts/device',
      expect.objectContaining({ method: 'PUT' })
    );
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({
      endpoint: 'https://push.example.test/me',
      mode: 'all',
      muted: [],
      nodes: false,
    });

    vi.useFakeTimers();
    setVisibility('hidden');
    act(() => handlers.current.onMessage(dm()));
    act(() => vi.advanceTimersByTime(400));
    expect(chime.playChime).not.toHaveBeenCalled();

    // on screen, the page chimes (the service worker shows nothing then)
    setVisibility('visible');
    vi.advanceTimersByTime(2000);
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('chimes in the background when the push rules are not saved yet', () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('{"detail":"nope"}', { status: 500 }))
    );
    vi.stubGlobal('Notification', { permission: 'granted' });
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    setVisibility('hidden');
    const { handlers } = setup();
    act(() => handlers.current.onMessage(dm()));
    act(() => vi.advanceTimersByTime(400));
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('a tab that cannot play sound does not take the turn from one that can', () => {
    chime.soundAvailable.mockReturnValue(false);
    const { handlers } = setup();
    act(() => handlers.current.onMessage(dm()));
    expect(window.localStorage.getItem(CROSS_TAB_KEY)).toBeNull();
  });

  it('a late or no longer wanted background chime is dropped', () => {
    vi.useFakeTimers();
    setVisibility('hidden');
    const { handlers } = setup();
    // the tab is suspended and wakes up long after the message
    act(() => handlers.current.onMessage(dm()));
    vi.setSystemTime(Date.now() + 10_000);
    act(() => vi.advanceTimersByTime(400));
    expect(chime.playChime).not.toHaveBeenCalled();
    // made quiet while the chime was waiting
    vi.setSystemTime(Date.now() + 5_000);
    const m = msg();
    act(() => handlers.current.onMessage(m));
    act(() => void setSoundMuted(`channel-${CHANNEL}`, true));
    act(() => vi.advanceTimersByTime(400));
    expect(chime.playChime).not.toHaveBeenCalled();
  });

  it('a quiet contact stays quiet when its full key becomes known', () => {
    const { base, handlers } = setup();
    const prefix = 'b'.repeat(12);
    setSoundMuted(`contact-${prefix}`, true);
    const contact = { public_key: DM, name: 'Bob', type: 1 } as Contact;
    act(() => handlers.current.onContactResolved(prefix, contact));
    expect(base.onContactResolved).toHaveBeenCalledWith(prefix, contact);
    expect(getSoundPrefs().muted).toEqual([`contact-${DM}`]);
  });

  it('skips the legacy desktop notification for history, echoes and quiet conversations', () => {
    const shown: Message[] = [];
    const notify = guardDesktopNotify((m: Message) => void shown.push(m));
    expect(guardDesktopNotify(notify)).toBe(guardDesktopNotify(notify));
    const { base, handlers } = setup();
    base.onMessage.mockImplementation((m: Message) => notify(m));
    const live = dm();
    const history = dm({ othex_backfill: true } as Partial<Message>);
    const echo = msg({ sender_name: MY_NAME });
    setSoundMuted(`channel-${'f'.repeat(32)}`, true);
    const quiet = msg({ conversation_key: 'f'.repeat(32) });
    act(() => {
      for (const m of [live, history, echo, quiet]) handlers.current.onMessage(m);
    });
    expect(shown).toEqual([live]);
  });

  it('with a push alert showing, the legacy notification is skipped and one sound plays', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('{"mode":"all","muted":0}'))
    );
    vi.stubGlobal('Notification', { permission: 'granted' });
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    const shown: Message[] = [];
    const notify = guardDesktopNotify((m: Message) => void shown.push(m));
    const { base, handlers } = setup({ isConversationNotificationsEnabled: () => true });
    base.onMessage.mockImplementation((m: Message) => notify(m));
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [])));

    // on screen, another window in use: the push alert is silent, the page chimes
    vi.spyOn(document, 'hasFocus').mockReturnValue(false);
    act(() => handlers.current.onMessage(dm()));
    expect(shown).toEqual([]);
    expect(chime.playChime).toHaveBeenCalledTimes(1);

    // in the background: the push alert sounds, nothing else
    vi.useFakeTimers();
    vi.setSystemTime(Date.now() + 5_000);
    setVisibility('hidden');
    act(() => handlers.current.onMessage(dm()));
    act(() => vi.advanceTimersByTime(400));
    expect(shown).toEqual([]);
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('saves rule changes in order, and at once when the app is closing', async () => {
    const bodies: { muted: string[]; keepalive: boolean }[] = [];
    let release: () => void = () => {};
    const fetchMock = vi.fn(async (_url: string, init: RequestInit) => {
      bodies.push({
        muted: JSON.parse(String(init.body)).muted,
        keepalive: init.keepalive === true,
      });
      if (bodies.length === 1) await new Promise<void>((r) => (release = r));
      return new Response('{"mode":"all","muted":0}');
    });
    vi.stubGlobal('fetch', fetchMock);
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    setup();
    await waitFor(() => expect(bodies).toHaveLength(1)); // first save, held open

    // a change, and the app goes to the background before the save delay ends
    act(() => void setSoundMuted(`channel-${CHANNEL}`, true));
    setVisibility('hidden');
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(bodies).toHaveLength(1); // waits for the save before it
    release();
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]).toEqual({ muted: [`channel-${CHANNEL}`], keepalive: true });
    await waitFor(() =>
      expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [`channel-${CHANNEL}`]))
    );
  });

  it('turning watch alerts off while the save turning them on is out still ends off', async () => {
    const bodies: { nodes: boolean }[] = [];
    let release: () => void = () => {};
    const fetchMock = vi.fn(async (_url: string, init: RequestInit) => {
      const nodes = JSON.parse(String(init.body)).nodes === true;
      bodies.push({ nodes });
      if (nodes) await new Promise<void>((r) => (release = r));
      return new Response('{}');
    });
    vi.stubGlobal('fetch', fetchMock);
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    setup();
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], false)));

    act(() => void setSoundPrefs({ nodeAlerts: true }));
    await waitFor(() => expect(bodies).toEqual([{ nodes: false }, { nodes: true }])); // held open
    act(() => void setSoundPrefs({ nodeAlerts: false }));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 500)); // past the save delay
    });
    release();
    await waitFor(() => expect(bodies).toHaveLength(3));
    expect(bodies[2]).toEqual({ nodes: false });
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], false)));
  });

  it('turning watch alerts off after a lost answer to the save turning them on still ends off', async () => {
    const bodies: { nodes: boolean }[] = [];
    const fetchMock = vi.fn(async (_url: string, init: RequestInit) => {
      const nodes = JSON.parse(String(init.body)).nodes === true;
      bodies.push({ nodes });
      // the server saves "on", but its answer never comes back
      if (nodes) throw new TypeError('Failed to fetch');
      return new Response('{}');
    });
    vi.stubGlobal('fetch', fetchMock);
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    setup();
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], false)));

    act(() => void setSoundPrefs({ nodeAlerts: true }));
    await waitFor(() => expect(bodies).toEqual([{ nodes: false }, { nodes: true }]));
    await act(async () => {});
    act(() => void setSoundPrefs({ nodeAlerts: false })); // before the retry
    await waitFor(() => expect(bodies).toHaveLength(3), { timeout: 2000 });
    expect(bodies[2]).toEqual({ nodes: false });
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], false)));
  });

  it('leaves the sound to the legacy desktop notification when it shows', () => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(false);
    const { handlers } = setup({ isConversationNotificationsEnabled: () => true });
    act(() => handlers.current.onMessage(dm()));
    expect(chime.playChime).not.toHaveBeenCalled();
  });
});

// ------------------------------------------------------------------ controls

describe('controls', () => {
  it('the chat header speaker quiets one conversation', () => {
    render(<ChatSoundToggle conversation={{ type: 'channel', id: CHANNEL, name: '#test' }} />);
    const button = screen.getByRole('button', { name: 'Quiet this conversation' });
    expect(button).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(button);
    expect(getSoundPrefs().muted).toEqual([`channel-${CHANNEL}`]);
    expect(button).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(button);
    expect(getSoundPrefs().muted).toEqual([]);
  });

  it('has no speaker outside conversations', () => {
    const { container } = render(
      <ChatSoundToggle conversation={{ type: 'raw', id: 'raw', name: 'Packets' }} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('settings change the mode and list quiet conversations', () => {
    setSoundMuted(`channel-${CHANNEL}`, true);
    render(<SoundSettings contacts={[]} channels={[{ key: CHANNEL, name: 'test' } as Channel]} />);
    fireEvent.click(screen.getByLabelText(/Direct messages and mentions only/));
    expect(getSoundPrefs().mode).toBe('important');
    fireEvent.click(screen.getByRole('checkbox', { name: /Play a sound for new messages/ }));
    expect(getSoundPrefs().enabled).toBe(false);
    expect(screen.getByText('#test')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Sound on' }));
    expect(getSoundPrefs().muted).toEqual([]);
    expect(screen.getByRole('button', { name: 'Turn on alerts for this device' })).toBeEnabled();
  });

  it('the favorite watch switch is off by default and sends nodes with the rules', async () => {
    const bodies: Record<string, unknown>[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init: RequestInit) => {
        bodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        return new Response('{"mode":"all","muted":0,"nodes":true}');
      })
    );
    vi.stubGlobal('Notification', { permission: 'granted' });
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    setup();
    render(<SoundSettings contacts={[]} channels={[]} />);
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], false)));
    expect(bodies[0]).toMatchObject({ nodes: false });

    const toggle = screen.getByRole('checkbox', { name: /Favorite goes quiet or comes back/ });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(getSoundPrefs().nodeAlerts).toBe(true);
    await waitFor(() => expect(getRulesSyncState().rulesKey).toBe(rulesKey('all', [], true)));
    expect(bodies[bodies.length - 1]).toEqual({
      endpoint: 'https://push.example.test/me',
      mode: 'all',
      muted: [],
      nodes: true,
    });
  });

  it('shows the favorite watch switch only once alerts are on for this device', () => {
    render(<SoundSettings contacts={[]} channels={[]} />);
    expect(
      screen.queryByRole('checkbox', { name: /Favorite goes quiet or comes back/ })
    ).not.toBeInTheDocument();
  });

  it('settings send a test alert to this device only', async () => {
    const fetchMock = vi.fn(async () => new Response('{"status":"sent"}'));
    vi.stubGlobal('fetch', fetchMock);
    push.state.isSubscribed = true;
    push.state.currentSubscriptionId = 'sub-1';
    push.state.allSubscriptions = [{ id: 'sub-1', endpoint: 'https://push.example.test/me' }];
    render(<SoundSettings contacts={[]} channels={[]} />);
    expect(screen.getByText('On for this device')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Send test alert' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        './api/othex/alerts/test',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ endpoint: 'https://push.example.test/me' }),
        })
      )
    );
  });
});
