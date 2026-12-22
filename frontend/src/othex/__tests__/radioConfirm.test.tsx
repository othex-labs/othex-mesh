import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';

import type { Conversation } from '../../types';

const h = vi.hoisted(() => ({
  section: null as null | Record<string, (...args: never[]) => Promise<void>>,
  api: { requestTrace: vi.fn(), requestPathDiscovery: vi.fn() },
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() }),
}));

vi.mock('../../components/settings/SettingsRadioSection', () => ({
  SettingsRadioSection: (props: NonNullable<typeof h.section>) => {
    h.section = props;
    return <p>radio section</p>;
  },
}));
vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  api: h.api,
}));
vi.mock('../../components/ui/sonner', () => ({ toast: h.toast }));

import { confirmRadioAction, NOT_SENT_MESSAGE } from '../ConfirmDialog';
import { withRadioConfirms, type RadioSectionHandlers } from '../radioConfirm';
import { SettingsModal } from '../../components/SettingsModal';
import { useConversationActions } from '../../hooks/useConversationActions';

function handlers(): RadioSectionHandlers {
  return {
    onSave: vi.fn().mockResolvedValue(undefined),
    onSaveAppSettings: vi.fn().mockResolvedValue(undefined),
    onSetPrivateKey: vi.fn().mockResolvedValue(undefined),
    onReboot: vi.fn().mockResolvedValue(undefined),
    onDisconnect: vi.fn().mockResolvedValue(undefined),
    onReconnect: vi.fn().mockResolvedValue(undefined),
    onAdvertise: vi.fn().mockResolvedValue(undefined),
    onDiscoverMesh: vi.fn().mockResolvedValue(undefined),
    onDiscoverRegions: vi.fn().mockResolvedValue(undefined),
  };
}

async function answer(button: 'Cancel' | string) {
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(
    Array.from(dialog.querySelectorAll('button')).find((b) => b.textContent === button)!
  );
}

describe('confirmRadioAction (dialog for code without its own)', () => {
  it('resolves false on Cancel and true on Send', async () => {
    let p!: Promise<boolean>;
    act(() => {
      p = confirmRadioAction({ title: 'Send a test?', sends: 'This sends a test.' });
    });
    expect(await screen.findByText('Send a test?')).toBeInTheDocument();
    await answer('Cancel');
    await expect(p).resolves.toBe(false);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    act(() => {
      p = confirmRadioAction({ title: 'Send again?', sends: 'Again.', confirmLabel: 'Go' });
    });
    await answer('Go');
    await expect(p).resolves.toBe(true);
  });

  it('a newer request cancels the older one', async () => {
    let first!: Promise<boolean>;
    let second!: Promise<boolean>;
    act(() => {
      first = confirmRadioAction({ title: 'First?', sends: 'one' });
    });
    act(() => {
      second = confirmRadioAction({ title: 'Second?', sends: 'two' });
    });
    await expect(first).resolves.toBe(false);
    await answer('Cancel');
    await expect(second).resolves.toBe(false);
  });
});

describe('withRadioConfirms', () => {
  const no = vi.fn().mockResolvedValue(false);
  const yes = vi.fn().mockResolvedValue(true);
  beforeEach(() => {
    no.mockClear();
    yes.mockClear();
  });

  it('sends nothing on cancel', async () => {
    const raw = handlers();
    const w = withRadioConfirms(raw, 'Rowan', no);
    await w.onAdvertise('flood');
    await w.onAdvertise('zero_hop');
    await w.onDiscoverRegions(['aa']);
    await expect(w.onDiscoverMesh('repeaters')).rejects.toThrow(NOT_SENT_MESSAGE);
    await expect(w.onReboot()).rejects.toThrow(NOT_SENT_MESSAGE);
    await expect(w.onSave({ name: 'x' })).rejects.toThrow(NOT_SENT_MESSAGE);
    await expect(w.onSetPrivateKey('k')).rejects.toThrow(NOT_SENT_MESSAGE);
    await expect(w.onSaveAppSettings({ advert_interval: 3600 })).rejects.toThrow(NOT_SENT_MESSAGE);
    await expect(w.onSaveAppSettings({ flood_scope: 'west' })).rejects.toThrow(NOT_SENT_MESSAGE);
    for (const fn of Object.values(raw)) expect(fn).not.toHaveBeenCalled();
  });

  it('passes through after yes, and asks nothing for settings that do not touch the radio', async () => {
    const raw = handlers();
    const w = withRadioConfirms(raw, 'Rowan', yes);
    await w.onAdvertise('flood');
    expect(raw.onAdvertise).toHaveBeenCalledWith('flood');
    expect(yes.mock.calls[0][0].sends).toMatch(/flood advert .* Rowan/);
    await w.onSave({ name: 'x' });
    expect(raw.onSave).toHaveBeenCalledWith({ name: 'x' }, undefined);
    expect(yes.mock.calls[1][0].detail).toBe('Name: x');
    yes.mockClear();
    await w.onSaveAppSettings({ known_regions: ['a'] });
    expect(yes).not.toHaveBeenCalled();
    expect(raw.onSaveAppSettings).toHaveBeenCalledWith({ known_regions: ['a'] });
  });
});

describe('writes are bound to the radio that was confirmed', () => {
  it('also when another radio connects while the question is open', async () => {
    const raw = handlers();
    const ctx = { config: { name: 'Rowan', public_key: 'aa11' } as never };
    const w = withRadioConfirms(
      raw,
      'Rowan',
      async () => {
        ctx.config = { name: 'Other', public_key: 'bb22' } as never;
        return true;
      },
      ctx
    );
    await w.onSave({ name: 'x' });
    await w.onSaveAppSettings({ flood_scope: 'west' }); // written to the radio
    await w.onSaveAppSettings({ advert_interval: 3600 }); // kept on the server
    await w.onReboot();
    expect(raw.onSave).toHaveBeenCalledWith({ name: 'x' }, 'aa11');
    expect(vi.mocked(raw.onSaveAppSettings).mock.calls).toEqual([
      [{ flood_scope: 'west' }, 'aa11'],
      [{ advert_interval: 3600 }],
    ]);
    expect(raw.onReboot).toHaveBeenLastCalledWith('aa11');
    // a new private key means a new public key: the reboot after it cannot name the old one
    await w.onSetPrivateKey('k');
    await w.onReboot();
    expect(raw.onSetPrivateKey).toHaveBeenCalledWith('k', 'aa11');
    expect(raw.onReboot).toHaveBeenLastCalledWith(undefined);
  });
});

describe('SettingsModal radio section asks first', () => {
  it('shows the Radio page card and asks before pausing the connection', async () => {
    const raw = handlers();
    h.section = null;
    render(
      <SettingsModal
        open
        pageMode
        externalSidebarNav
        desktopSection="radio"
        config={{ name: 'Rowan' } as never}
        health={null}
        appSettings={{} as never}
        onClose={vi.fn()}
        {...raw}
        meshDiscovery={null}
        meshDiscoveryLoadingTarget={null}
        regionDiscovery={null}
        regionDiscoveryLoading={false}
        onHealthRefresh={vi.fn()}
        onRefreshAppSettings={vi.fn()}
      />
    );
    // Othex 1.1: the full radio controls live on the Radio page now.
    expect(
      screen.getByText(
        'Radio name, frequency, keys, adverts and discovery are managed in Radio controls.'
      )
    ).toBeInTheDocument();
    expect(h.section).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Stop Trying' }));
    expect(await screen.findByText('Pause the radio connection?')).toBeInTheDocument();
    await answer('Cancel');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(raw.onDisconnect).not.toHaveBeenCalled();
    expect(h.toast.error).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Stop Trying' }));
    await answer('Pause');
    await waitFor(() => expect(raw.onDisconnect).toHaveBeenCalledTimes(1));
  });
});

describe('trace and path discovery ask first', () => {
  const KEY = 'ab'.repeat(32);
  const convo: Conversation = { type: 'contact', id: KEY, name: 'Alice' };
  const args = () => ({
    activeConversation: convo,
    activeConversationRef: { current: convo },
    setContacts: vi.fn(),
    setChannels: vi.fn(),
    observeMessage: vi.fn(() => ({ added: true, activeConversation: true })),
    messageInputRef: { current: null },
  });
  afterEach(() => {
    h.api.requestTrace.mockReset();
    h.api.requestPathDiscovery.mockReset();
    h.toast.mockClear();
  });

  it('Cancel on trace sends nothing', async () => {
    const { result } = renderHook(() => useConversationActions(args()));
    let p!: Promise<void>;
    act(() => {
      p = result.current.handleTrace();
    });
    expect(await screen.findByText('Trace Alice?')).toBeInTheDocument();
    await answer('Cancel');
    await p;
    expect(h.api.requestTrace).not.toHaveBeenCalled();
    expect(h.toast).not.toHaveBeenCalled();
  });

  it('Send on trace runs it', async () => {
    h.api.requestTrace.mockResolvedValue({ remote_snr: 1, local_snr: 2, path_len: 1 });
    const { result } = renderHook(() => useConversationActions(args()));
    let p!: Promise<void>;
    act(() => {
      p = result.current.handleTrace();
    });
    await answer('Send');
    await p;
    expect(h.api.requestTrace).toHaveBeenCalledWith(KEY);
  });

  it('Cancel on path discovery rejects with the not-sent note and sends nothing', async () => {
    const { result } = renderHook(() => useConversationActions(args()));
    let p!: Promise<unknown>;
    act(() => {
      p = result.current.handlePathDiscovery(KEY);
    });
    expect(await screen.findByText('Find a path to Alice?')).toBeInTheDocument();
    await answer('Cancel');
    await expect(p).rejects.toThrow(NOT_SENT_MESSAGE);
    expect(h.api.requestPathDiscovery).not.toHaveBeenCalled();
  });
});

describe('trace page confirm', () => {
  it('asks before a path trace and sends nothing on cancel', async () => {
    const { confirmedRadioTrace } = await import('../radioConfirm');
    const send = vi.fn().mockResolvedValue({ path_len: 1, timeout_seconds: 5, nodes: [] });
    (h.api as Record<string, unknown>).requestRadioTrace = send;
    const hop = { public_key: 'ab'.repeat(32) };
    let p!: Promise<unknown>;
    act(() => {
      p = confirmedRadioTrace(4, [hop]);
    });
    expect(await screen.findByText('Run this trace?')).toBeInTheDocument();
    await answer('Cancel');
    await expect(p).rejects.toThrow(NOT_SENT_MESSAGE);
    expect(send).not.toHaveBeenCalled();
    act(() => {
      p = confirmedRadioTrace(4, [hop]);
    });
    await answer('Send trace');
    await expect(p).resolves.toMatchObject({ path_len: 1 });
    expect(send).toHaveBeenCalledWith(4, [hop]);
  });
});
