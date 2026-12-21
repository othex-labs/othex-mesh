import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const toastMock = vi.hoisted(() =>
  Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    loading: vi.fn(() => 'reading'),
    dismiss: vi.fn(),
  })
);
vi.mock('../../components/ui/sonner', () => ({ toast: toastMock }));
// a 409 makes apiErrors wrap toast.error; the wrapper still calls this spy
const toastError = toastMock.error;

const apiMock = vi.hoisted(() => ({ getChannelDetail: vi.fn() }));
vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  api: apiMock,
}));

import { ChannelInfoPane } from '../../components/ChannelInfoPane';
import { NewMessageModal } from '../../components/NewMessageModal';
import type { Channel } from '../../types';
import {
  DismissedRadioChannels,
  othexAfterChannelCreated,
  othexConfirmChannelDelete,
  putConfirmText,
  refreshChannelSlots,
  resetChannelRadioState,
} from '../channelRadio';
import { handleOthexChatEvent } from '../chat/chatEvents';

const NEW_KEY = 'AB'.repeat(16);
const ON_KEY = 'CD'.repeat(16);

function makeChannel(key: string, name: string, onRadio = false): Channel {
  return {
    key,
    name,
    is_hashtag: name.startsWith('#'),
    on_radio: onRadio,
    last_read_at: null,
    favorite: false,
    muted: false,
  };
}

interface Call {
  method: string;
  url: string;
  body: unknown;
}

let calls: Call[] = [];

function slotMap(protect = true, slots: Record<string, number> = { [ON_KEY]: 3 }) {
  return {
    radio_id: null,
    radio_label: 'Main radio (Rowan)',
    device: 'abc123',
    known: true,
    protect_radio: protect,
    read_only: false,
    slots,
  };
}

type Responder = (call: Call) => { status?: number; body: unknown } | undefined;

function stubServer(respond: Responder) {
  calls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const call = {
        method: init?.method ?? 'GET',
        url: String(url),
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      };
      calls.push(call);
      const res = respond(call) ?? { status: 404, body: { detail: 'not stubbed' } };
      const status = res.status ?? 200;
      return {
        ok: status < 400,
        status,
        statusText: '',
        json: () => Promise.resolve(res.body),
      };
    })
  );
}

function protectedServer(extra: Responder = () => undefined, protect = true) {
  stubServer((call) => {
    const hit = extra(call);
    if (hit) return hit;
    if (call.url.includes('/radio-slots')) return { body: slotMap(protect) };
    if (call.url.includes('/put-on-radio/plan'))
      return {
        body: {
          radio_id: null,
          radio_label: 'Main radio (Rowan)',
          channel_name: '#hike',
          device: 'abc123',
          on_radio: false,
          slot: 4,
        },
      };
    if (call.url.endsWith('/put-on-radio'))
      return {
        body: { radio_id: null, radio_label: 'Main radio (Rowan)', status: 'written', slot: 4 },
      };
    return undefined;
  });
}

const posts = (part: string) => calls.filter((c) => c.method === 'POST' && c.url.includes(part));

beforeEach(() => {
  resetChannelRadioState();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.querySelectorAll('[data-othex-confirm-host],[data-othex-delete-host]').forEach((el) => {
    el.innerHTML = '';
  });
});

function pane(channel: Channel) {
  apiMock.getChannelDetail.mockResolvedValue({
    channel,
    message_counts: { last_1h: 0, last_24h: 0, last_48h: 0, last_7d: 0, all_time: 0 },
    first_message_at: null,
    unique_sender_count: 0,
    top_senders_24h: [],
    path_hash_width_24h: {
      total_packets: 0,
      single_byte: 0,
      double_byte: 0,
      triple_byte: 0,
      single_byte_pct: 0,
      double_byte_pct: 0,
      triple_byte_pct: 0,
    },
  });
  return render(
    <ChannelInfoPane
      channelKey={channel.key}
      onClose={() => {}}
      channels={[channel]}
      onToggleFavorite={() => {}}
    />
  );
}

describe('channel info: on the radio or not', () => {
  it('shows Put on radio for a channel the radio does not hold', async () => {
    protectedServer();
    pane(makeChannel(NEW_KEY, '#hike'));
    expect(await screen.findByText('Not on Main radio (Rowan)')).toBeInTheDocument();
    const button = screen.getByRole('button', { name: 'Put on radio' });
    expect(button.className).toContain('min-h-[48px]');
    expect(button.className).toContain('font-normal');
  });

  it('shows the slot and no button for a channel on the radio', async () => {
    protectedServer();
    pane(makeChannel(ON_KEY, '#hilltop', true));
    expect(await screen.findByText('On Main radio (Rowan), slot 3')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Put on radio' })).toBeNull();
    expect(screen.queryByText('On Radio')).toBeNull(); // upstream badge replaced
  });

  it('stays out of the way when the radio is not protected', async () => {
    protectedServer(undefined, false);
    pane(makeChannel(NEW_KEY, '#hike', true));
    expect(await screen.findByText('On Radio')).toBeInTheDocument();
    await waitFor(() => expect(calls.some((c) => c.url.includes('/radio-slots'))).toBe(true));
    expect(screen.queryByRole('button', { name: 'Put on radio' })).toBeNull();
    expect(screen.queryByTestId('othex-channel-radio')).toBeNull();
  });

  it('asks with the exact slot and radio, then writes that slot', async () => {
    protectedServer();
    pane(makeChannel(NEW_KEY, '#hike'));
    fireEvent.click(await screen.findByRole('button', { name: 'Put on radio' }));
    const text = putConfirmText('#hike', 4, 'Main radio (Rowan)');
    expect(text).toBe(
      'Writes #hike into empty slot 4 on Main radio (Rowan). Nothing else on the radio changes.'
    );
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(posts('/put-on-radio/plan')).toHaveLength(1);
    expect(calls.filter((c) => c.url.endsWith('/put-on-radio'))).toHaveLength(0);
    const dialog = screen.getByRole('dialog');
    expect(dialog).toHaveTextContent('Put #hike on Main radio (Rowan)?');
    fireEvent.click(
      Array.from(dialog.querySelectorAll('button')).find(
        (b) => b.textContent === 'Put #hike on radio'
      )!
    );
    await waitFor(() => expect(toastMock.success).toHaveBeenCalled());
    const put = calls.filter((c) => c.url.endsWith('/put-on-radio'));
    expect(put).toHaveLength(1);
    expect(put[0].url).toContain(`/channels/${NEW_KEY}/put-on-radio`);
    expect(put[0].body).toEqual({ radio_id: null, slot: 4, device: 'abc123', name: '#hike' });
    expect(toastMock.success).toHaveBeenCalledWith('#hike is on Main radio (Rowan) in slot 4');
  });

  it('asks nothing and writes nothing when the radio gave no identity', async () => {
    protectedServer((call) =>
      call.url.includes('/put-on-radio/plan')
        ? {
            body: {
              radio_id: null,
              radio_label: 'Main radio (Rowan)',
              channel_name: '#hike',
              device: null,
              on_radio: false,
              slot: 4,
            },
          }
        : undefined
    );
    pane(makeChannel(NEW_KEY, '#hike'));
    fireEvent.click(await screen.findByRole('button', { name: 'Put on radio' }));
    await waitFor(() => expect(toastError).toHaveBeenCalled());
    expect(toastError.mock.calls[0][0]).toBe('#hike was not put on the radio');
    expect(screen.queryByRole('dialog', { name: /Put #hike/ })).toBeNull();
    expect(calls.filter((c) => c.url.endsWith('/put-on-radio'))).toHaveLength(0);
  });

  it('writes nothing when the confirm is cancelled', async () => {
    protectedServer();
    pane(makeChannel(NEW_KEY, '#hike'));
    fireEvent.click(await screen.findByRole('button', { name: 'Put on radio' }));
    await screen.findByText(putConfirmText('#hike', 4, 'Main radio (Rowan)'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Put #hike/ })).toBeNull());
    expect(calls.filter((c) => c.url.endsWith('/put-on-radio'))).toHaveLength(0);
  });

  it('shows the full-radio message and writes nothing', async () => {
    protectedServer((call) =>
      call.url.includes('/plan')
        ? {
            status: 409,
            body: { detail: "The radio's channel slots are full. Free one on the radio first." },
          }
        : undefined
    );
    pane(makeChannel(NEW_KEY, '#hike'));
    fireEvent.click(await screen.findByRole('button', { name: 'Put on radio' }));
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('#hike was not put on the radio', {
        description: "The radio's channel slots are full. Free one on the radio first.",
      })
    );
    expect(calls.filter((c) => c.url.endsWith('/put-on-radio'))).toHaveLength(0);
  });
});

describe('add channel: Also put it on the radio', () => {
  function modal(onCreateHashtagChannel = vi.fn().mockResolvedValue(undefined)) {
    return render(
      <NewMessageModal
        open
        undecryptedCount={0}
        onClose={vi.fn()}
        onCreateContact={vi.fn()}
        onCreateChannel={vi.fn().mockResolvedValue(undefined)}
        onCreateHashtagChannel={onCreateHashtagChannel}
        onBulkAddHashtagChannels={vi.fn().mockResolvedValue(undefined)}
        prefillRequest={{ tab: 'hashtag', hashtagName: 'hike', id: 1 } as never}
      />
    );
  }

  it('is offered on the hashtag and private tabs, not bulk', async () => {
    protectedServer();
    const user = userEvent.setup();
    modal();
    expect(await screen.findByLabelText('Also put it on the radio')).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: /Private/i }));
    expect(await screen.findByLabelText('Also put it on the radio')).toBeInTheDocument();
    const bulk = screen.queryByRole('tab', { name: /Bulk/i });
    if (bulk) {
      await user.click(bulk);
      expect(screen.queryByLabelText('Also put it on the radio')).toBeNull();
    }
  });

  it('is hidden when the radio is not protected', async () => {
    protectedServer(undefined, false);
    modal();
    await waitFor(() => expect(calls.some((c) => c.url.includes('/radio-slots'))).toBe(true));
    expect(screen.queryByLabelText('Also put it on the radio')).toBeNull();
  });

  it('when ticked, the new channel goes through the same ask-first flow', async () => {
    protectedServer();
    const user = userEvent.setup();
    const create = vi.fn(async (name: string) => {
      othexAfterChannelCreated({ key: NEW_KEY, name, is_hashtag: true }); // as the hook does
    });
    modal(create);
    await user.click(await screen.findByLabelText('Also put it on the radio'));
    await user.click(screen.getByRole('button', { name: 'Create' }));
    expect(create).toHaveBeenCalledWith('#hike', false);
    expect(
      await screen.findByText(putConfirmText('#hike', 4, 'Main radio (Rowan)'))
    ).toBeInTheDocument();
    expect(posts('/put-on-radio/plan')).toHaveLength(1);
  });

  it('when not ticked, creating writes nothing to the radio', async () => {
    protectedServer();
    const user = userEvent.setup();
    const create = vi.fn(async (name: string) => {
      othexAfterChannelCreated({ key: NEW_KEY, name, is_hashtag: true });
    });
    modal(create);
    await screen.findByLabelText('Also put it on the radio');
    await user.click(screen.getByRole('button', { name: 'Create' }));
    expect(create).toHaveBeenCalled();
    expect(posts('/put-on-radio')).toHaveLength(0);
  });
});

describe('delete: app only, or app and radio', () => {
  const hilltop = makeChannel(ON_KEY, '#hilltop', true);

  it('uses the normal delete when the radio does not hold the channel', async () => {
    protectedServer();
    await expect(othexConfirmChannelDelete(NEW_KEY, makeChannel(NEW_KEY, '#hike'))).resolves.toBe(
      null
    );
  });

  it('offers both choices; app only clears nothing', async () => {
    protectedServer();
    let result: Promise<unknown>;
    await act(async () => {
      result = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    expect(await screen.findByRole('button', { name: 'Remove from app only' })).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Remove from app and radio' })
    ).toHaveAccessibleDescription('Clears slot 3 on Main radio (Rowan)');
    fireEvent.click(screen.getByRole('button', { name: 'Remove from app only' }));
    await expect(result!).resolves.toBe('app-only');
    expect(posts('/clear-from-radio')).toHaveLength(0);
  });

  it('app and radio clears exactly that slot first', async () => {
    protectedServer((call) =>
      call.url.includes('/clear-from-radio')
        ? { body: { status: 'cleared', slot: 3, radio_id: null } }
        : undefined
    );
    let result: Promise<unknown>;
    await act(async () => {
      result = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Remove from app and radio' }));
    await expect(result!).resolves.toBe('cleared');
    const clear = posts('/clear-from-radio');
    expect(clear).toHaveLength(1);
    expect(clear[0].url).toContain(`/channels/${ON_KEY}/clear-from-radio`);
    expect(clear[0].body).toEqual({ radio_id: null, slot: 3, device: 'abc123' });
  });

  it('clears nothing when the slot map gave no radio identity', async () => {
    protectedServer((call) =>
      call.url.includes('/radio-slots') ? { body: { ...slotMap(), device: null } } : undefined
    );
    let result: Promise<unknown>;
    await act(async () => {
      result = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Remove from app and radio' }));
    await expect(result!).resolves.toBe('cancel');
    expect(posts('/clear-from-radio')).toHaveLength(0);
    expect(toastError).toHaveBeenCalled();
  });

  it('a refused clear deletes nothing', async () => {
    protectedServer((call) =>
      call.url.includes('/clear-from-radio')
        ? { status: 409, body: { detail: 'Slot 3 no longer holds this channel.' } }
        : undefined
    );
    let result: Promise<unknown>;
    await act(async () => {
      result = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    fireEvent.click(await screen.findByRole('button', { name: /Remove from app and radio/ }));
    await expect(result!).resolves.toBe('cancel');
    expect(toastError).toHaveBeenCalled();
  });

  it('cancel stops the delete', async () => {
    protectedServer();
    let result: Promise<unknown>;
    await act(async () => {
      result = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    const dialog = await screen.findByTestId('othex-delete-channel');
    fireEvent.click(
      Array.from(dialog.querySelectorAll('button')).find((b) => b.textContent === 'Cancel')!
    );
    await expect(result!).resolves.toBe('cancel');
  });

  it('a second delete of the same channel while one is open does nothing', async () => {
    protectedServer();
    let first: Promise<unknown>;
    await act(async () => {
      first = othexConfirmChannelDelete(ON_KEY, hilltop);
    });
    await screen.findByRole('button', { name: 'Remove from app only' });
    await expect(othexConfirmChannelDelete(ON_KEY, hilltop)).resolves.toBe('cancel');
    fireEvent.click(screen.getByRole('button', { name: 'Remove from app only' }));
    await expect(first!).resolves.toBe('app-only');
    expect(posts('/clear-from-radio')).toHaveLength(0);
  });
});

describe('channels removed from the app', () => {
  it('lists them with their slot and restores one', async () => {
    let restored = false;
    stubServer((call) => {
      if (call.url.endsWith('/dismissed'))
        return {
          body: restored
            ? []
            : [
                {
                  key: ON_KEY,
                  name: '#testingnow',
                  dismissed_at: 1,
                  on_radio: [{ radio_id: 1, radio_label: 'Main radio', slot: 9 }],
                },
              ],
        };
      if (call.url.includes('/restore')) {
        restored = true;
        return { body: { status: 'restored', key: ON_KEY, name: '#testingnow' } };
      }
      return undefined;
    });
    render(<DismissedRadioChannels />);
    expect(await screen.findByText('#testingnow')).toBeInTheDocument();
    expect(screen.getByText('Main radio, slot 9')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
    expect(await screen.findByText('None.')).toBeInTheDocument();
    expect(posts(`/dismissed/${ON_KEY}/restore`)).toHaveLength(1);
    expect(toastMock.success).toHaveBeenCalledWith('#testingnow is back in the app');
  });
});

describe('live slot changes', () => {
  beforeEach(() => resetChannelRadioState());
  afterEach(() => vi.unstubAllGlobals());

  it('othex_channel_slots refreshes the held map for that radio only', async () => {
    protectedServer();
    await refreshChannelSlots(null);
    const slotGets = () => calls.filter((c) => c.url.includes('/radio-slots')).length;
    expect(slotGets()).toBe(1);
    await act(async () => {
      expect(handleOthexChatEvent('othex_channel_slots', { radio_id: 9 })).toBe(true);
    });
    expect(slotGets()).toBe(1); // another radio
    await act(async () => {
      handleOthexChatEvent('othex_channel_slots', { radio_id: null });
    });
    expect(slotGets()).toBe(2);
  });
});
