import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import type { Message } from '../../types';
import { AnalyzerSettings } from '../AnalyzerSettings';
import { OwnDelivery } from '../chat/DeliveryChip';
import {
  analyzerSwitchHeard,
  applyAnalyzerSwitchEvent,
  applyMeshHeardEvent,
  getAnalyzerLookups,
  markAnalyzerSwitchStale,
  noteMeshHeardSocketOpen,
  refreshMeshHeard,
  resetMeshHeardForTests,
} from '../chat/meshHeard';
import {
  analyzerNodeUrlFor,
  isFullPublicKey,
  resetAnalyzerLookupsForTests,
  useAnalyzerLookupsOn,
} from '../networkApi';

const KEY = 'AB'.repeat(32);
const PACKET = 'https://analyzer.mc.flmesh.us/#/packets/63afe935a1459022';

const own = (): Message =>
  ({
    id: 7,
    type: 'CHAN',
    conversation_key: 'AB'.repeat(16),
    text: 'MyNode: hi',
    sender_timestamp: 100,
    received_at: 100,
    paths: null,
    txt_type: 0,
    signature: null,
    outgoing: true,
    acked: 0,
  }) as Message;

/** A finished chat record with its analyzer link, heard live while lookups were on. */
function showLinkedChip() {
  act(() => applyAnalyzerSwitchEvent({ enabled: true }));
  act(() =>
    applyMeshHeardEvent({
      message_id: 7,
      hash: '63afe935a1459022',
      sent_at: 100,
      checks: 2,
      observers: 33,
      done: true,
      ask_again_in: null,
      url: PACKET,
    })
  );
  const view = render(<OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />);
  expect(view.container.querySelector(`a[href="${PACKET}"]`)).not.toBeNull();
  return view;
}

function lookups(enabled: boolean) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
    init?.method === 'PUT'
      ? new Response(init.body as string)
      : new Response(JSON.stringify({ enabled }))
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function Probe() {
  return <p data-testid="probe">{useAnalyzerLookupsOn() ? 'on' : 'off'}</p>;
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetAnalyzerLookupsForTests();
  resetMeshHeardForTests();
});

describe('analyzer links (1.2.0)', () => {
  it('builds a node page only from a full key, never a prefix or a name', () => {
    expect(isFullPublicKey(KEY)).toBe(true);
    expect(isFullPublicKey('abababababab')).toBe(false);
    expect(isFullPublicKey('Acme Ridge')).toBe(false);
    expect(isFullPublicKey(null)).toBe(false);
    expect(analyzerNodeUrlFor(KEY)).toBe(
      `https://analyzer.mc.flmesh.us/#/nodes/${KEY.toLowerCase()}`
    );
    expect(analyzerNodeUrlFor('abab')).toBeNull();
  });

  it('reads the switch once for every link, then follows it', async () => {
    const fetchMock = lookups(false);
    render(
      <>
        <Probe />
        <Probe />
      </>
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.getAllByTestId('probe').map((p) => p.textContent)).toEqual(['off', 'off']);
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    expect(screen.getAllByTestId('probe').map((p) => p.textContent)).toEqual(['on', 'on']);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('a switch change heard while no link is shown counts on the next one', async () => {
    const fetchMock = lookups(true);
    const first = render(<Probe />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('on'));
    first.unmount();
    act(() => applyAnalyzerSwitchEvent({ enabled: false }));
    render(<Probe />);
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
    await act(async () => {});
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('reads the server again on each mount until the switch is heard, never showing an old value', async () => {
    // The socket is down (no switch event this session): a link mounted later must
    // not show from the value an earlier link read.
    const first = lookups(true);
    const one = render(<Probe />);
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('on'));
    expect(first).toHaveBeenCalledTimes(1);
    one.unmount();

    const second = lookups(false); // turned off on the server meanwhile
    render(<Probe />);
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
    await waitFor(() => expect(second).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
  });

  it('many links mounting together share one request, and a failed read keeps them hidden', async () => {
    let answer: (r: Response) => void = () => {};
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)));
    vi.stubGlobal('fetch', fetchMock);
    render(
      <>
        {Array.from({ length: 12 }, (_, i) => (
          <Probe key={i} />
        ))}
      </>
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await act(async () => answer(new Response('nope', { status: 500 })));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(new Set(screen.getAllByTestId('probe').map((p) => p.textContent))).toEqual(
      new Set(['off'])
    );
  });

  it('once the switch is heard over the socket, a new link asks nothing', async () => {
    const fetchMock = lookups(false);
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    render(<Probe />);
    expect(screen.getByTestId('probe')).toHaveTextContent('on');
    await act(async () => {});
    expect(screen.getByTestId('probe')).toHaveTextContent('on');
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes('lookups'))).toHaveLength(0);
  });

  it('a chat answer saying "on" is not the live word: a new link still reads the server', async () => {
    // Another device turned lookups off while this page's socket was down; a chat
    // answer from before still says on.
    const fetchMock = vi.fn(async (url: string) =>
      String(url).includes('mesh-heard')
        ? new Response(JSON.stringify({ enabled: true, items: [] }))
        : new Response(JSON.stringify({ enabled: false }))
    );
    vi.stubGlobal('fetch', fetchMock);
    const msg = {
      id: 7,
      type: 'CHAN',
      conversation_key: 'AB'.repeat(16),
      text: 'MyNode: hi',
      sender_timestamp: 100,
      received_at: 100,
      paths: null,
      txt_type: 0,
      signature: null,
      outgoing: true,
      acked: 0,
    } as Message;
    render(<OwnDelivery msg={msg} nowSeconds={500} onOpen={null} onResend={() => {}} />);
    await waitFor(() => expect(analyzerSwitchHeard()).toBe(true));

    render(<Probe />);
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('lookups'))).toBe(true)
    );
    await act(async () => {});
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
  });

  it.each([
    ['the socket went down', () => markAnalyzerSwitchStale()],
    ['the socket came back', () => refreshMeshHeard()],
  ])('a switch event from before %s is not trusted by a new link', async (_label, drop) => {
    const fetchMock = lookups(false);
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    act(() => drop());
    render(<Probe />);
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('lookups'))).toBe(true)
    );
    await act(async () => {});
    expect(screen.getByTestId('probe')).toHaveTextContent('off');
  });

  it.each([
    ['the server read after the reconnect', () => refreshMeshHeard()],
    ['a live event on the new socket', () => applyAnalyzerSwitchEvent({ enabled: true })],
  ])(
    'a link opened while the socket was down shows again on %s, though the switch never changed',
    async (_label, back) => {
      let up = false;
      const fetchMock = vi.fn(async () =>
        up ? new Response(JSON.stringify({ enabled: true })) : new Response('', { status: 503 })
      );
      vi.stubGlobal('fetch', fetchMock);
      act(() => applyAnalyzerSwitchEvent({ enabled: true }));
      act(() => markAnalyzerSwitchStale());
      render(<Probe />);
      await waitFor(() => expect(fetchMock).toHaveBeenCalled());
      await act(async () => {});
      expect(screen.getByTestId('probe')).toHaveTextContent('off');
      up = true;
      await act(async () => {
        back();
      });
      await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('on'));
    }
  );

  it('an old "on" read answered after a reconnect says "off" never brings the link back', async () => {
    let release: () => void = () => {};
    let calls = 0;
    const fetchMock = vi.fn(async () => {
      calls += 1;
      if (calls === 1) {
        await new Promise<void>((r) => (release = r)); // slow, from before the drop
        return new Response(JSON.stringify({ enabled: true }));
      }
      return new Response(JSON.stringify({ enabled: false })); // turned off meanwhile
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Probe />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    act(() => markAnalyzerSwitchStale());
    await act(async () => {
      refreshMeshHeard();
    });
    await waitFor(() => expect(analyzerSwitchHeard()).toBe(false));
    render(<Probe />); // a link opened now must not join the old read
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(screen.getAllByTestId('probe').map((p) => p.textContent)).toEqual(['off', 'off']);
  });

  it('Settings links the analyzer only while lookups are on', async () => {
    lookups(false);
    render(<AnalyzerSettings />);
    const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
    await waitFor(() => expect(sw).not.toBeDisabled());
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('Analyzer: analyzer.mc.flmesh.us')).toBeInTheDocument();
    fireEvent.click(sw);
    const link = await screen.findByRole('link', { name: 'Open the mesh analyzer' });
    expect(link).toHaveAttribute('href', 'https://analyzer.mc.flmesh.us');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link.className).toContain('min-h-[44px]');
  });

  it('a slow switch read after a reconnect never undoes a newer event that changed nothing', async () => {
    let release: () => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        await new Promise<void>((r) => (release = r));
        return new Response(JSON.stringify({ enabled: true })); // read before it went off
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: false }));
    act(() => refreshMeshHeard());
    act(() => applyAnalyzerSwitchEvent({ enabled: false })); // the newer word, unchanged
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it('Settings never shows a read from before a reconnect over the fresh word after it', async () => {
    let calls = 0;
    let release: () => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        calls += 1;
        if (calls === 1) {
          await new Promise<void>((r) => (release = r));
          return new Response(JSON.stringify({ enabled: false })); // from before the drop
        }
        return new Response(JSON.stringify({ enabled: true }));
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    render(<AnalyzerSettings />);
    await waitFor(() => expect(calls).toBe(1));
    act(() => markAnalyzerSwitchStale());
    await act(async () => {
      refreshMeshHeard();
    });
    await act(async () => {
      release();
    });
    await act(async () => {});
    const sw = screen.getByRole('switch', { name: 'Analyzer lookups' });
    expect(sw).toHaveAttribute('aria-checked', 'true');
  });

  it('a cached chat link hides when the switch read after the socket went down says off', async () => {
    const view = showLinkedChip();
    lookups(false); // turned off on another page while the socket was down
    await act(async () => {
      markAnalyzerSwitchStale();
    });
    await waitFor(() => expect(view.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
  });

  it('a cached chat link hides when another link reads "off" while the socket is down', async () => {
    const view = showLinkedChip();
    let calls = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        calls += 1;
        if (calls === 1) return new Response('', { status: 503 }); // the read on the drop
        return String(url).includes('mesh-heard')
          ? new Response(JSON.stringify({ enabled: false, items: [] }))
          : new Response(JSON.stringify({ enabled: false }));
      })
    );
    await act(async () => {
      markAnalyzerSwitchStale();
    });
    render(<Probe />);
    await waitFor(() => expect(view.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
  });

  it('a record answer from before a newer unchanged event never turns lookups back on', async () => {
    let release: () => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (!String(url).includes('mesh-heard')) return new Promise<Response>(() => {});
        await new Promise<void>((r) => (release = r));
        return new Response(JSON.stringify({ enabled: true, items: [] })); // from before
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: false }));
    const view = render(<OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    view.unmount(); // the chat is left
    act(() => applyAnalyzerSwitchEvent({ enabled: false })); // the newer word
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it('a closed chat opened again after the socket went down asks before trusting its link', async () => {
    const view = showLinkedChip();
    view.unmount();
    const fetchMock = vi.fn(async (url: string) =>
      String(url).includes('mesh-heard')
        ? new Response(JSON.stringify({ enabled: false, items: [] })) // turned off elsewhere
        : new Response(JSON.stringify({ enabled: false }))
    );
    vi.stubGlobal('fetch', fetchMock);
    act(() => markAnalyzerSwitchStale());
    const again = render(
      <OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />
    );
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes('mesh-heard'))).toBe(true)
    );
    await waitFor(() => expect(again.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
  });

  // Every switch answer carries the server's revision; an older one never wins.
  const RECORD = {
    message_id: 7,
    hash: '63afe935a1459022',
    sent_at: 100,
    checks: 2,
    observers: 33,
    done: true,
    ask_again_in: null,
    url: PACKET,
  };

  it('a slow record answer older than the switch Settings read never turns lookups back on', async () => {
    let release: () => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (String(url).includes('mesh-heard')) {
          await new Promise<void>((r) => (release = r));
          return new Response(JSON.stringify({ enabled: true, rev: 2, items: [RECORD] }));
        }
        return new Response(JSON.stringify({ enabled: false, rev: 3 })); // turned off since
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 1 }));
    act(() => markAnalyzerSwitchStale()); // the socket is down
    const chat = render(<OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    chat.unmount();
    render(<AnalyzerSettings />);
    const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
    await waitFor(() => expect(sw).not.toBeDisabled());
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByRole('link', { name: 'Open the mesh analyzer' })).toBeNull();
  });

  it('a chat opened again a second time while the socket is down asks again', async () => {
    const view = showLinkedChip();
    view.unmount();
    let on = true;
    const fetchMock = vi.fn(async (url: string) =>
      String(url).includes('mesh-heard')
        ? new Response(
            JSON.stringify(
              on
                ? { enabled: true, rev: 1, items: [RECORD] }
                : { enabled: false, rev: 2, items: [] }
            )
          )
        : new Response(JSON.stringify({ enabled: on, rev: on ? 1 : 2 }))
    );
    vi.stubGlobal('fetch', fetchMock);
    const asks = () => fetchMock.mock.calls.filter(([url]) => String(url).includes('mesh-heard'));
    act(() => markAnalyzerSwitchStale());
    const first = render(
      <OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />
    );
    await waitFor(() => expect(asks()).toHaveLength(1));
    await act(async () => {});
    expect(first.container.querySelector(`a[href="${PACKET}"]`)).not.toBeNull();
    first.unmount();
    on = false; // turned off elsewhere, the socket still down
    const again = render(
      <OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />
    );
    await waitFor(() => expect(asks()).toHaveLength(2));
    await waitFor(() => expect(again.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
  });

  it('a turn-on answered after a reconnect read a newer "off" never turns lookups back on', async () => {
    let release: () => void = () => {};
    let offElsewhere = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          offElsewhere = true; // stored (rev 2), then another page turns it off (rev 3)
          await new Promise<void>((r) => (release = r)); // its answer comes late
          return new Response(JSON.stringify({ enabled: true, rev: 2 }));
        }
        return new Response(JSON.stringify({ enabled: false, rev: offElsewhere ? 3 : 1 }));
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 1 }));
    render(<AnalyzerSettings />);
    const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
    await waitFor(() => expect(sw).not.toBeDisabled());
    fireEvent.click(sw); // its event is missed: the socket goes down
    act(() => markAnalyzerSwitchStale());
    await act(async () => {
      refreshMeshHeard(); // back: the read says off
    });
    await act(async () => {});
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
    expect(sw).toHaveAttribute('aria-checked', 'false');
  });

  it('a switch event older than a word already read is not the switch', () => {
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 5 }));
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 4 }));
    expect(analyzerSwitchHeard()).toBe(false);
  });

  const chat = () =>
    render(<OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />);

  function server(state: { on: boolean; rev: number }) {
    const fetchMock = vi.fn(async (url: string) =>
      String(url).includes('mesh-heard')
        ? new Response(
            JSON.stringify({
              enabled: state.on,
              rev: state.rev,
              items: state.on ? [RECORD] : [],
            })
          )
        : new Response(JSON.stringify({ enabled: state.on, rev: state.rev }))
    );
    vi.stubGlobal('fetch', fetchMock);
    return () => fetchMock.mock.calls.filter(([url]) => String(url).includes('mesh-heard'));
  }

  it('a record first fetched while the socket is down is asked for again when reopened', async () => {
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 1 }));
    const state = { on: true, rev: 1 };
    const asks = server(state);
    act(() => markAnalyzerSwitchStale()); // nothing cached yet
    const first = chat();
    await waitFor(() => expect(asks()).toHaveLength(1));
    await waitFor(() =>
      expect(first.container.querySelector(`a[href="${PACKET}"]`)).not.toBeNull()
    );
    first.unmount();
    Object.assign(state, { on: false, rev: 2 }); // off elsewhere, the socket still down
    const again = chat();
    await waitFor(() => expect(asks()).toHaveLength(2));
    await waitFor(() => expect(again.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
  });

  it('once the socket is open, a finished record is not asked for again on reopen', async () => {
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 1 }));
    const asks = server({ on: true, rev: 1 });
    act(() => markAnalyzerSwitchStale()); // the first try failed
    act(() => noteMeshHeardSocketOpen()); // then it opened
    const first = chat();
    await waitFor(() => expect(asks()).toHaveLength(1));
    await act(async () => {});
    first.unmount();
    chat();
    await act(async () => {});
    expect(asks()).toHaveLength(1);
  });

  it('a server whose revision went back (a restored database) is believed, not asked forever', async () => {
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 1_700_000_000_000 }));
    const asks = server({ on: false, rev: 5 });
    const view = chat();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 400));
    });
    expect(asks().length).toBeLessThanOrEqual(3);
    expect(analyzerSwitchHeard()).toBe(false);
    expect(view.container.querySelector(`a[href="${PACKET}"]`)).toBeNull();
  });

  it('an "on" read sent before an "off" with the same revision is from before it', async () => {
    let release: () => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        await new Promise<void>((r) => (release = r));
        return new Response(JSON.stringify({ enabled: true, rev: 5 }));
      })
    );
    const read = getAnalyzerLookups();
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 5 }));
    release();
    expect(await read).toBe(false);
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it('a turn-off answered after a reconnect read from before it still turns lookups off', async () => {
    let release: () => void = () => {};
    let stored = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          await new Promise<void>((r) => (release = r)); // reaches the server late
          stored = true;
          return new Response(JSON.stringify({ enabled: false, rev: 2 }));
        }
        return new Response(JSON.stringify({ enabled: !stored, rev: stored ? 2 : 1 }));
      })
    );
    render(<AnalyzerSettings />); // Settings' own read says on (no event yet)
    const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
    await waitFor(() => expect(sw).not.toBeDisabled());
    fireEvent.click(sw);
    act(() => markAnalyzerSwitchStale()); // down before the change is stored
    await act(async () => {
      refreshMeshHeard(); // back: the read (from before the change) says on
    });
    await act(async () => {});
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
    expect(sw).toHaveAttribute('aria-checked', 'false');
  });

  it('a record fetched before the first socket open is read again when it opens', async () => {
    const state = { on: true, rev: 1 };
    const asks = server(state);
    const first = chat(); // the page just loaded: the socket is not open yet
    await waitFor(() =>
      expect(first.container.querySelector(`a[href="${PACKET}"]`)).not.toBeNull()
    );
    first.unmount();
    Object.assign(state, { on: false, rev: 2 }); // off elsewhere before the socket opened
    await act(async () => {
      noteMeshHeardSocketOpen();
    });
    const again = chat();
    await waitFor(() => expect(asks().length).toBeGreaterThan(1));
    await waitFor(() => expect(again.container.querySelector(`a[href="${PACKET}"]`)).toBeNull());
    expect(analyzerSwitchHeard()).toBe(false);
  });

  for (const [was, now] of [
    [true, false],
    [false, true],
  ] as const) {
    it(`a late answer from before a restore (${now ? 'on' : 'off'}) never beats the restored server's word`, async () => {
      let release: () => void = () => {};
      let restored = false;
      vi.stubGlobal(
        'fetch',
        vi.fn(async (_url: string, init?: RequestInit) => {
          if (init?.method === 'PUT') {
            await new Promise<void>((r) => (release = r)); // answered late by the old run
            return new Response(JSON.stringify({ enabled: now, rev: 11, boot: 'a' }));
          }
          return new Response(
            JSON.stringify(
              restored
                ? { enabled: was, rev: 4, boot: 'b' } // restored from a backup, restarted
                : { enabled: was, rev: 10, boot: 'a' }
            )
          );
        })
      );
      act(() => applyAnalyzerSwitchEvent({ enabled: was, rev: 10, boot: 'a' }));
      render(<AnalyzerSettings />);
      const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
      await waitFor(() => expect(sw).not.toBeDisabled());
      fireEvent.click(sw);
      restored = true;
      act(() => markAnalyzerSwitchStale());
      await act(async () => {
        refreshMeshHeard(); // back: the restored server's word
      });
      await act(async () => {});
      await act(async () => {
        release();
      });
      await act(async () => {});
      expect(analyzerSwitchHeard()).toBe(was);
      expect(sw).toHaveAttribute('aria-checked', String(was));
    });
  }

  it('an answer still on the way when the socket first opens is read again', async () => {
    let release: () => void = () => {};
    let asks = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (!String(url).includes('mesh-heard'))
          return new Response(JSON.stringify({ enabled: false, rev: 2, boot: '1000.a1' }));
        if (++asks === 1) {
          await new Promise<void>((r) => (release = r)); // read before the switch went off
          return new Response(
            JSON.stringify({ enabled: true, rev: 1, boot: '1000.a1', items: [RECORD] })
          );
        }
        return new Response(JSON.stringify({ enabled: false, rev: 2, boot: '1000.a1', items: [] }));
      })
    );
    const first = chat(); // the page just loaded: the socket is not open yet
    await waitFor(() => expect(asks).toBe(1));
    await act(async () => {
      noteMeshHeardSocketOpen(); // off elsewhere before it opened
      release();
    });
    await waitFor(() => expect(asks).toBe(2));
    await act(async () => {});
    expect(first.container.querySelector(`a[href="${PACKET}"]`)).toBeNull();
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it('Settings that read "on" before the socket first opened reads again when it opens', async () => {
    const state = { enabled: true, rev: 1, boot: '1000.a1' };
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(state)))
    );
    render(<AnalyzerSettings />);
    await screen.findByTestId('othex-analyzer-home');
    Object.assign(state, { enabled: false, rev: 2 }); // off elsewhere before it opened
    await act(async () => {
      noteMeshHeardSocketOpen();
    });
    await waitFor(() => expect(screen.queryByTestId('othex-analyzer-home')).toBeNull());
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it("a restarted server's switch event that comes before its read is its word", async () => {
    let release: () => void = () => {};
    let back = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        if (!back) return new Response(JSON.stringify({ enabled: true, rev: 11, boot: '1000.a1' }));
        await new Promise<void>((r) => (release = r)); // read before the event below
        return new Response(JSON.stringify({ enabled: true, rev: 4, boot: '2000.b2' }));
      })
    );
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 11, boot: '1000.a1' }));
    render(<AnalyzerSettings />);
    await screen.findByTestId('othex-analyzer-home');
    back = true;
    act(() => markAnalyzerSwitchStale());
    await act(async () => {
      refreshMeshHeard(); // restarted on a database restored from a backup
    });
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 5, boot: '2000.b2' }));
    await act(async () => {
      release();
    });
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
    expect(screen.queryByTestId('othex-analyzer-home')).toBeNull();
  });

  for (const [was, now, putFirst] of [
    [true, false, true],
    [true, false, false],
    [false, true, true],
    [false, true, false],
  ] as const) {
    it(`a PUT answered late by the old run (${now ? 'on' : 'off'}, ${putFirst ? 'before' : 'after'} the restarted server's read) never beats it`, async () => {
      let putBack: () => void = () => {};
      let getBack: () => void = () => {};
      let restored = false;
      vi.stubGlobal(
        'fetch',
        vi.fn(async (_url: string, init?: RequestInit) => {
          if (init?.method === 'PUT') {
            await new Promise<void>((r) => (putBack = r));
            return new Response(JSON.stringify({ enabled: now, rev: 11, boot: '1000.a1' }));
          }
          if (!restored)
            return new Response(JSON.stringify({ enabled: was, rev: 10, boot: '1000.a1' }));
          await new Promise<void>((r) => (getBack = r));
          return new Response(JSON.stringify({ enabled: was, rev: 4, boot: '2000.b2' }));
        })
      );
      act(() => applyAnalyzerSwitchEvent({ enabled: was, rev: 10, boot: '1000.a1' }));
      render(<AnalyzerSettings />);
      const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
      await waitFor(() => expect(sw).not.toBeDisabled());
      fireEvent.click(sw);
      restored = true;
      act(() => markAnalyzerSwitchStale());
      await act(async () => {
        refreshMeshHeard();
      });
      for (const back of putFirst ? [putBack, getBack] : [getBack, putBack]) {
        await act(async () => {
          back();
        });
        await act(async () => {});
      }
      await act(async () => {});
      expect(analyzerSwitchHeard()).toBe(was);
      expect(sw).toHaveAttribute('aria-checked', String(was));
    });
  }

  for (const [first, then] of [
    [false, true],
    [true, false],
  ] as const) {
    it(`a restarted server whose clock went back: its event (${first ? 'on' : 'off'}) beats its own older read`, async () => {
      let release: () => void = () => {};
      let back = false;
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => {
          if (!back)
            return new Response(JSON.stringify({ enabled: then, rev: 20, boot: '2000.a1' }));
          await new Promise<void>((r) => (release = r)); // read before the event below
          return new Response(JSON.stringify({ enabled: then, rev: 11, boot: '1000.b2' }));
        })
      );
      act(() => noteMeshHeardSocketOpen());
      act(() => applyAnalyzerSwitchEvent({ enabled: then, rev: 20, boot: '2000.a1' }));
      render(<AnalyzerSettings />);
      const sw = await screen.findByRole('switch', { name: 'Analyzer lookups' });
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', String(then)));
      back = true;
      act(() => markAnalyzerSwitchStale());
      await act(async () => {
        refreshMeshHeard(); // restarted, its clock earlier than the run before
      });
      act(() => applyAnalyzerSwitchEvent({ enabled: first, rev: 12, boot: '1000.b2' }));
      await act(async () => {
        release();
      });
      await act(async () => {});
      expect(analyzerSwitchHeard()).toBe(first);
      expect(sw).toHaveAttribute('aria-checked', String(first));
    });
  }

  it("Settings' own newer read wins over an older read that answered first", async () => {
    let releaseOld: () => void = () => {};
    let releaseNew: () => void = () => {};
    let reads = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        reads += 1;
        if (reads === 1) {
          await new Promise<void>((r) => (releaseOld = r)); // the read after the disconnect
          return new Response(JSON.stringify({ enabled: true, rev: 10, boot: '1000.a1' }));
        }
        await new Promise<void>((r) => (releaseNew = r)); // Settings', after the change
        return new Response(JSON.stringify({ enabled: false, rev: 11, boot: '1000.a1' }));
      })
    );
    act(() => noteMeshHeardSocketOpen());
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 10, boot: '1000.a1' }));
    const linked = render(
      <OwnDelivery msg={own()} nowSeconds={500} onOpen={null} onResend={null} />
    );
    act(() => markAnalyzerSwitchStale()); // down; turned off elsewhere meanwhile
    await waitFor(() => expect(reads).toBe(1));
    render(<AnalyzerSettings />);
    await waitFor(() => expect(reads).toBe(2));
    await act(async () => {
      releaseOld();
    });
    await act(async () => {
      releaseNew();
    });
    await act(async () => {});
    const sw = screen.getByRole('switch', { name: 'Analyzer lookups' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(analyzerSwitchHeard()).toBe(false);
    expect(linked.container.querySelector(`a[href="${PACKET}"]`)).toBeNull();
  });

  it('a read from a run that is over never beats the run heard on the open socket', async () => {
    let releaseOld: () => void = () => {};
    let reads = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        reads += 1;
        if (reads === 1) {
          await new Promise<void>((r) => (releaseOld = r)); // Settings', before the restart
          return new Response(JSON.stringify({ enabled: true, rev: 20, boot: '2000.a1' }));
        }
        return new Response(JSON.stringify({ enabled: false, rev: 12, boot: '1000.b2' }));
      })
    );
    render(<AnalyzerSettings />);
    await waitFor(() => expect(reads).toBe(1));
    // Restarted with its clock set back, then the socket opens to it.
    await act(async () => {
      noteMeshHeardSocketOpen();
    });
    act(() => applyAnalyzerSwitchEvent({ enabled: false, rev: 12, boot: '1000.b2' }));
    await act(async () => {
      releaseOld();
    });
    await act(async () => {});
    const sw = screen.getByRole('switch', { name: 'Analyzer lookups' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(analyzerSwitchHeard()).toBe(false);
    await expect(getAnalyzerLookups()).resolves.toBe(false);
    expect(analyzerSwitchHeard()).toBe(false);
  });

  it('an answer sent while the socket was open, arriving after it went down, is not live', async () => {
    let releaseOld: () => void = () => {};
    let reads = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        reads += 1;
        if (reads === 1) {
          await new Promise<void>((r) => (releaseOld = r)); // Settings', to the old run
          return new Response(JSON.stringify({ enabled: true, rev: 20, boot: '1000.a1' }));
        }
        return new Response(JSON.stringify({ enabled: false, rev: 5, boot: '2000.b2' }));
      })
    );
    act(() => noteMeshHeardSocketOpen());
    act(() => applyAnalyzerSwitchEvent({ enabled: true, rev: 20, boot: '1000.a1' }));
    render(<AnalyzerSettings />);
    await waitFor(() => expect(reads).toBe(1));
    // Down; restarted (a later run) and turned off; read while still down.
    await act(async () => {
      markAnalyzerSwitchStale();
    });
    await waitFor(() => expect(reads).toBe(2));
    await act(async () => {});
    expect(analyzerSwitchHeard()).toBe(false);
    await act(async () => {
      releaseOld(); // the old run's answer, before the socket is back
    });
    await act(async () => {});
    const sw = screen.getByRole('switch', { name: 'Analyzer lookups' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(analyzerSwitchHeard()).toBe(false);
    await expect(getAnalyzerLookups()).resolves.toBe(false);
  });
});
