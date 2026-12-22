// Othex 1.1.7: how the "mesh N" records are fetched: retries, the server's
// ask-again delay (never the browser clock), refresh on reopen and reconnect,
// and the switch turned off meaning no chip.
import { act, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Message } from '../../types';
import { useWebSocket } from '../../useWebSocket';
import { AnalyzerSettings } from '../AnalyzerSettings';
import { OwnDelivery } from '../chat/DeliveryChip';
import {
  applyAnalyzerSwitchEvent,
  applyMeshHeardEvent,
  noteMeshHeardSocketOpen,
  peekMeshHeard,
  refreshMeshHeard,
  resetMeshHeardForTests,
  setAnalyzerLookups,
  type MeshHeard,
} from '../chat/meshHeard';

const URL = 'https://analyzer.mc.flmesh.us/#/packets/63afe935a1459022';

function rec(over: Partial<MeshHeard> = {}): MeshHeard {
  return {
    message_id: 7,
    hash: '63afe935a1459022',
    sent_at: 100,
    checks: 2,
    observers: 33,
    done: true,
    ask_again_in: null,
    url: URL,
    ...over,
  };
}

const own = (id = 7): Message =>
  ({
    id,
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

const reply = (items: MeshHeard[], enabled = true) =>
  new Response(JSON.stringify({ enabled, items }));

function show(id = 7) {
  return render(<OwnDelivery msg={own(id)} nowSeconds={500} onOpen={null} onResend={() => {}} />);
}

const ids = (call: unknown[]) => String(call[0]).split('ids=')[1];
/** Only the "mesh N" record fetches (the socket hook may fetch other things). */
const meshCalls = () =>
  fetchMock.mock.calls.filter((c) => String(c[0]).startsWith('./api/othex/mesh-heard'));

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.useFakeTimers();
  resetMeshHeardForTests();
  fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  resetMeshHeardForTests();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('a failed fetch', () => {
  it.each([
    ['offline', () => Promise.reject(new TypeError('offline'))],
    ['server error', () => Promise.resolve(new Response('', { status: 500 }))],
  ])('%s: tries again after 2, 6 and 18 s, then stops loading', async (_name, fail) => {
    fetchMock.mockImplementation(fail);
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(peekMeshHeard(7)).toBeUndefined();
    expect(screen.queryByTestId('resend-chip')).toBeNull(); // unknown: no Resend yet
    for (const [wait, calls] of [
      [2_000, 2],
      [6_000, 3],
      [18_000, 4],
    ]) {
      await act(() => vi.advanceTimersByTimeAsync(wait - 100));
      expect(fetchMock).toHaveBeenCalledTimes(calls - 1);
      await act(() => vi.advanceTimersByTimeAsync(200));
      expect(fetchMock).toHaveBeenCalledTimes(calls);
    }
    expect(peekMeshHeard(7)).toBeNull(); // gave up: plain words, Resend as before
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(30_000));
    expect(fetchMock).toHaveBeenCalledTimes(4); // then only once a minute (below)

    // The connection comes back: asked again, and the answer shows.
    fetchMock.mockImplementation(() => Promise.resolve(reply([rec()])));
    act(() => refreshMeshHeard());
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls()).toHaveLength(5); // plus one read of the switch
    expect(fetchMock).toHaveBeenCalledTimes(6);
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 33');
    expect(screen.queryByTestId('resend-chip')).toBeNull();
  });
});

describe('every ask failed', () => {
  it('an open record is asked again a minute later, so Resend is not hidden for good', async () => {
    fetchMock.mockResolvedValueOnce(
      reply([rec({ done: false, checks: 1, observers: 0, ask_again_in: 10 })])
    );
    fetchMock.mockImplementation(() => Promise.reject(new TypeError('offline')));
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    // the ask at 10 s and its three retries (2, 6, 18 s) all fail; the final event was missed
    await act(() => vi.advanceTimersByTimeAsync(10_000 + 2_000 + 6_000 + 18_000 + 1_000));
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(peekMeshHeard(7)).toMatchObject({ done: false });
    expect(screen.queryByTestId('resend-chip')).toBeNull();
    fetchMock.mockImplementation(() => Promise.resolve(reply([rec({ observers: 0 })])));
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(fetchMock).toHaveBeenCalledTimes(6);
    expect(peekMeshHeard(7)).toMatchObject({ done: true, observers: 0 });
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
  });

  it('a server that stays down is asked once a minute, not with the quick retries again', async () => {
    fetchMock.mockResolvedValueOnce(
      reply([rec({ done: false, checks: 1, observers: 0, ask_again_in: 10 })])
    );
    fetchMock.mockImplementation(() => Promise.reject(new TypeError('offline')));
    show();
    await act(() => vi.advanceTimersByTimeAsync(10_000 + 2_000 + 6_000 + 18_000 + 1_000));
    expect(fetchMock).toHaveBeenCalledTimes(5); // gave up
    for (let n = 6; n <= 8; n += 1) {
      await act(() => vi.advanceTimersByTimeAsync(59_000));
      expect(fetchMock).toHaveBeenCalledTimes(n - 1);
      await act(() => vi.advanceTimersByTimeAsync(1_100));
      expect(fetchMock).toHaveBeenCalledTimes(n);
    }
  });
});

describe('the switch off', () => {
  it('shows no chip even if the server sent records', async () => {
    fetchMock.mockResolvedValue(reply([rec()], false));
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(peekMeshHeard(7)).toBeNull();
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
  });

  it('turned off in Settings: shown chips go at once', async () => {
    let on = true;
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        on = JSON.parse(String(init.body)).enabled;
        return new Response(JSON.stringify({ enabled: on }));
      }
      return reply(on ? [rec()] : [], on);
    });
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toBeInTheDocument();
    await act(async () => {
      await setAnalyzerLookups(false);
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
    // a record pushed just before the switch went off brings no chip back
    act(() => applyMeshHeardEvent(rec()));
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
  });

  it('turned on again (here or on another page): nothing cached decides Resend', async () => {
    let on = false;
    fetchMock.mockImplementation(async () => reply(on ? [rec()] : [], on));
    const view = show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(peekMeshHeard(7)).toBeNull();
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument(); // off: Resend as before
    view.unmount(); // the conversation is left
    on = true;
    act(() => applyAnalyzerSwitchEvent({ enabled: true })); // turned on on another page
    expect(peekMeshHeard(7)).toBeUndefined();
    show(); // and opened again
    expect(screen.queryByTestId('resend-chip')).toBeNull(); // unknown: no Resend yet
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 33');
    expect(screen.queryByTestId('resend-chip')).toBeNull(); // the mesh heard it
  });

  it('an answer that left before the switch went off is dropped', async () => {
    let on = true;
    let late: ((r: Response) => void) | null = null;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        on = JSON.parse(String(init.body)).enabled;
        return new Response(JSON.stringify({ enabled: on }));
      }
      if (late === null && String(url).includes('mesh-heard')) {
        return new Promise<Response>((resolve) => {
          late = resolve;
        });
      }
      return reply(on ? [rec()] : [], on);
    });
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(late).not.toBeNull(); // the first ask is still out
    await act(async () => {
      await setAnalyzerLookups(false);
      await vi.advanceTimersByTimeAsync(50);
    });
    await act(async () => {
      late!(reply([rec()], true)); // answered from before the switch
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
    act(() => applyMeshHeardEvent(rec()));
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull(); // still off
  });

  it('an answer that says the switch changed elsewhere starts over', async () => {
    let on = true;
    fetchMock.mockImplementation(async () =>
      reply(on ? [rec({ done: false, checks: 1, ask_again_in: 10 })] : [], on)
    );
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(peekMeshHeard(7)).toMatchObject({ done: false });
    on = false; // turned off on another page, and the event was missed
    await act(() => vi.advanceTimersByTimeAsync(10_100));
    expect(peekMeshHeard(7)).toBeNull();
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
  });

  it('a late answer to our own change does not undo a newer change from another page', async () => {
    let answer: ((r: Response) => void) | null = null;
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        return new Promise<Response>((resolve) => {
          answer = resolve;
        });
      }
      return new Response(JSON.stringify({ enabled: false }));
    });
    render(<AnalyzerSettings />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    const toggle = screen.getByRole('switch');
    act(() => toggle.click()); // on, here
    act(() => applyAnalyzerSwitchEvent({ enabled: true })); // the server's word on ours
    act(() => applyAnalyzerSwitchEvent({ enabled: false })); // then off on another page
    await act(async () => {
      answer!(new Response(JSON.stringify({ enabled: true }))); // our answer, late
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });

  it('a late answer to our own change loses to a newer event, even one matching the old state', async () => {
    let answer: ((r: Response) => void) | null = null;
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        return new Promise<Response>((resolve) => {
          answer = resolve;
        });
      }
      return new Response(JSON.stringify({ enabled: false }));
    });
    render(<AnalyzerSettings />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    const toggle = screen.getByRole('switch');
    act(() => applyAnalyzerSwitchEvent({ enabled: false })); // known: off
    act(() => toggle.click()); // on, here; its own "on" event is missed
    act(() => applyAnalyzerSwitchEvent({ enabled: false })); // then off on another page
    await act(async () => {
      answer!(new Response(JSON.stringify({ enabled: true })));
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });

  it('Settings follows a change made on another page', async () => {
    fetchMock.mockImplementation(async () => new Response(JSON.stringify({ enabled: false })));
    render(<AnalyzerSettings />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    const toggle = screen.getByRole('switch');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    act(() => applyMeshHeardEvent(rec())); // not the switch: nothing changes
    act(() => applyAnalyzerSwitchEvent({ enabled: true }));
    expect(toggle).toHaveAttribute('aria-checked', 'true');
  });
});

describe('asking again', () => {
  it('waits the delay the server gives, whatever the browser clock says', async () => {
    // sent_at 100 is long ago by this browser's clock; only ask_again_in counts.
    fetchMock.mockResolvedValueOnce(
      reply([rec({ done: false, checks: 1, observers: null, ask_again_in: 20 })])
    );
    fetchMock.mockResolvedValue(reply([rec()]));
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(19_000));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(1_100));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(peekMeshHeard(7)).toMatchObject({ done: true, observers: 33 });
    await act(() => vi.advanceTimersByTimeAsync(300_000));
    expect(fetchMock).toHaveBeenCalledTimes(2); // done: no more asking
  });

  it('without the server delay, a fixed 30 s', async () => {
    fetchMock.mockResolvedValueOnce(
      reply([rec({ done: false, checks: 0, observers: null, ask_again_in: undefined })])
    );
    fetchMock.mockResolvedValue(reply([rec()]));
    show();
    await act(() => vi.advanceTimersByTimeAsync(50));
    await act(() => vi.advanceTimersByTimeAsync(29_000));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(1_100));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('a conversation opened again asks for open records, not finished ones', async () => {
    noteMeshHeardSocketOpen(); // the live connection is up
    fetchMock.mockResolvedValue(
      reply([rec(), rec({ message_id: 8, done: false, checks: 1, ask_again_in: 60 })])
    );
    const first = render(
      <>
        <OwnDelivery msg={own(7)} nowSeconds={500} onOpen={null} onResend={() => {}} />
        <OwnDelivery msg={own(8)} nowSeconds={500} onOpen={null} onResend={() => {}} />
      </>
    );
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    first.unmount();
    render(
      <>
        <OwnDelivery msg={own(7)} nowSeconds={500} onOpen={null} onResend={() => {}} />
        <OwnDelivery msg={own(8)} nowSeconds={500} onOpen={null} onResend={() => {}} />
      </>
    );
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(ids(fetchMock.mock.calls[1])).toBe('8');
  });
});

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  readyState = 1;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: ((error: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }
  close(): void {
    this.readyState = 3;
    this.onclose?.();
  }
  send(): void {}
}

describe('the live connection comes back', () => {
  const original = globalThis.WebSocket;
  beforeEach(() => {
    MockWebSocket.instances = [];
    globalThis.WebSocket = MockWebSocket as unknown as typeof WebSocket;
  });
  afterEach(() => {
    globalThis.WebSocket = original;
  });

  it('asks again for every shown record (events may have been missed)', async () => {
    fetchMock.mockResolvedValue(
      reply([rec(), rec({ message_id: 8, done: false, checks: 1, ask_again_in: 60 })])
    );
    show(7);
    show(8);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls()).toHaveLength(1);
    renderHook(() => useWebSocket({}));
    act(() => MockWebSocket.instances[0].onopen?.());
    await act(() => vi.advanceTimersByTimeAsync(50));
    // The first connect reads again what was fetched before it (a switch change before
    // it was never heard), and the switch with it (not known yet: asked once more).
    await act(() => vi.advanceTimersByTimeAsync(1_000)); // the switch read, then its asks
    const afterFirst = meshCalls().length;
    expect(afterFirst).toBeGreaterThan(1);
    expect(ids(meshCalls()[afterFirst - 1])).toBe('7,8');
    act(() => MockWebSocket.instances[0].close());
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    const again = MockWebSocket.instances[MockWebSocket.instances.length - 1];
    expect(again).not.toBe(MockWebSocket.instances[0]);
    const beforeBack = meshCalls().length;
    act(() => again.onopen?.());
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls()).toHaveLength(beforeBack + 1); // one batch for every shown message
    expect(ids(meshCalls()[beforeBack])).toBe('7,8');
  });

  it('a record known only from an event is cleared too when the switch went off meanwhile', async () => {
    fetchMock.mockImplementation(async () => reply([], false));
    act(() => applyMeshHeardEvent(rec())); // pushed live, never fetched
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    act(() => refreshMeshHeard()); // back after the switch went off elsewhere
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
  });

  it('an open record answered "off" before the switch read clears a finished one too', async () => {
    let on = true;
    let meshDown = true;
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes('analyzer/lookups')) return new Promise<Response>(() => {}); // hangs
      if (meshDown) throw new TypeError('offline');
      return reply(
        on ? [rec({ message_id: 8, done: false, checks: 1, ask_again_in: 10 })] : [],
        on
      );
    });
    act(() => applyMeshHeardEvent(rec())); // 7 finished, pushed live
    show(7);
    show(8); // 8 is asked, and that ask fails
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 33');
    on = false; // off elsewhere; then 8's retry is answered before any switch read
    meshDown = false;
    await act(() => vi.advanceTimersByTimeAsync(2_200));
    expect(screen.queryAllByTestId('mesh-heard-link')).toHaveLength(0);
  });

  it('a record left while the switch read failed is not trusted when shown again', async () => {
    let on = true;
    let switchDown = false;
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes('analyzer/lookups')) {
        if (switchDown) throw new TypeError('offline');
        return new Response(JSON.stringify({ enabled: on }));
      }
      return reply(on ? [rec()] : [], on);
    });
    const view = show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toBeInTheDocument();
    view.unmount();
    on = false;
    switchDown = true;
    act(() => refreshMeshHeard()); // reconnect with nothing shown; the read fails
    await act(() => vi.advanceTimersByTimeAsync(120_000));
    show(7); // the conversation is opened again
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
  });

  it('a finished record left before the retry after a failed reconnect is asked for when shown again', async () => {
    let on = true;
    let down = false;
    fetchMock.mockImplementation(async () => {
      if (down) throw new TypeError('offline');
      return reply(on ? [rec()] : [], on);
    });
    const view = show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 33');
    on = false; // off elsewhere while the connection was down
    down = true;
    act(() => refreshMeshHeard()); // both reads fail
    await act(() => vi.advanceTimersByTimeAsync(500));
    view.unmount(); // left before the first retry
    down = false;
    await act(() => vi.advanceTimersByTimeAsync(120_000));
    const before = meshCalls().length;
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls().length).toBe(before + 1); // asked, though it was finished
    await act(() => vi.advanceTimersByTimeAsync(50)); // "off": starts over once
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
  });

  it('an answer still on the way at a reconnect is dropped', async () => {
    let release: (r: Response) => void = () => {};
    let first = true;
    fetchMock.mockImplementation((url: string) => {
      if (String(url).includes('analyzer/lookups')) return Promise.reject(new TypeError('offline'));
      if (first) {
        first = false;
        return new Promise<Response>((r) => (release = r));
      }
      return Promise.resolve(reply([], false));
    });
    const view = show(7);
    await act(() => vi.advanceTimersByTimeAsync(50)); // the fetch is out
    view.unmount();
    act(() => refreshMeshHeard()); // the switch read fails
    await act(async () => {
      release(reply([rec()], true)); // the old answer, from before the switch went off
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(peekMeshHeard(7)).toBeUndefined();
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls()).toHaveLength(2);
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
  });

  it('a switch read from an earlier reconnect that answers last is dropped (Settings)', async () => {
    let release: (r: Response) => void = () => {};
    let mode: 'on' | 'hold' = 'on';
    fetchMock.mockImplementation((url: string) => {
      if (!String(url).includes('analyzer/lookups')) return Promise.resolve(reply([], true));
      if (mode === 'hold') return new Promise<Response>((r) => (release = r));
      return Promise.resolve(new Response(JSON.stringify({ enabled: true })));
    });
    render(<AnalyzerSettings />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    act(() => applyAnalyzerSwitchEvent({ enabled: true })); // the switch is known: on
    const toggle = screen.getByRole('switch');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    mode = 'hold';
    act(() => refreshMeshHeard()); // this read hangs
    mode = 'on';
    act(() => refreshMeshHeard()); // a later reconnect reads "on"
    await act(() => vi.advanceTimersByTimeAsync(50));
    await act(async () => {
      release(new Response(JSON.stringify({ enabled: false }))); // the older read, last
      await vi.advanceTimersByTimeAsync(50);
    });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
  });

  it('an open record whose server stays down after a reconnect is asked once a minute after giving up', async () => {
    let down = false;
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes('analyzer/lookups'))
        return new Response(JSON.stringify({ enabled: true }));
      if (down) throw new TypeError('offline');
      return reply([rec({ done: false, ask_again_in: 51 })]);
    });
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(meshCalls()).toHaveLength(1);
    down = true;
    act(() => refreshMeshHeard());
    // The reconnect ask, then 2, 6 and 18 s: given up at about 26 s.
    await act(() => vi.advanceTimersByTimeAsync(50 + 2_000 + 6_000 + 18_000 + 1_000));
    expect(meshCalls()).toHaveLength(5);
    await act(() => vi.advanceTimersByTimeAsync(57_000)); // past the 51 s ask-again
    expect(meshCalls()).toHaveLength(5);
    await act(() => vi.advanceTimersByTimeAsync(4_000)); // a minute after giving up
    expect(meshCalls()).toHaveLength(6);
  });

  it('a failed read of the switch after a reconnect is tried again (Settings)', async () => {
    let on = false;
    let switchDown = false;
    fetchMock.mockImplementation(async () => {
      if (switchDown) throw new TypeError('offline');
      return new Response(JSON.stringify({ enabled: on }));
    });
    render(<AnalyzerSettings />);
    await act(() => vi.advanceTimersByTimeAsync(50));
    const toggle = screen.getByRole('switch');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    on = true; // turned on elsewhere while the connection was down
    switchDown = true;
    act(() => refreshMeshHeard());
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(toggle).toHaveAttribute('aria-checked', 'false'); // not known yet
    switchDown = false;
    await act(() => vi.advanceTimersByTimeAsync(5_100));
    expect(toggle).toHaveAttribute('aria-checked', 'true');
  });

  it('reconnects while the server stays down do not stack the minute asks', async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes('analyzer/lookups'))
        return new Response(JSON.stringify({ enabled: true }));
      throw new TypeError('offline');
    });
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50 + 2_000 + 6_000 + 18_000 + 1_000));
    expect(meshCalls()).toHaveLength(4); // gave up
    for (let i = 0; i < 3; i += 1) {
      act(() => refreshMeshHeard()); // the connection drops and comes back
      await act(() => vi.advanceTimersByTimeAsync(10_000));
    }
    const before = meshCalls().length;
    await act(() => vi.advanceTimersByTimeAsync(180_000));
    expect(meshCalls().length - before).toBeLessThanOrEqual(3); // once a minute, one chain
  });

  it('a switch change missed while it was down clears what was shown', async () => {
    let on = true;
    fetchMock.mockImplementation(async () => reply(on ? [rec()] : [], on));
    show(7);
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toBeInTheDocument();
    on = false; // turned off elsewhere while the connection was down
    act(() => refreshMeshHeard());
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.queryByTestId('mesh-heard-link')).toBeNull();
    expect(screen.getByTestId('resend-chip')).toBeInTheDocument();
    on = true; // and on again
    act(() => refreshMeshHeard());
    await act(() => vi.advanceTimersByTimeAsync(50));
    expect(screen.getByTestId('mesh-heard-link')).toHaveTextContent('mesh 33');
  });
});
