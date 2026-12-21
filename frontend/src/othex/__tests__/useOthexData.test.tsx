import { describe, expect, it } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

import { useOthexData } from '../networkApi';

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe('useOthexData', () => {
  it('aborts the older request and ignores its late answer', async () => {
    const calls: { signal: AbortSignal; d: ReturnType<typeof deferred<string>> }[] = [];
    const load = (signal: AbortSignal) => {
      const d = deferred<string>();
      calls.push({ signal, d });
      return d.promise;
    };
    const { result, rerender } = renderHook(({ id }) => useOthexData(load, [id]), {
      initialProps: { id: 1 },
    });
    rerender({ id: 2 });
    expect(calls).toHaveLength(2);
    expect(calls[0].signal.aborted).toBe(true);
    expect(calls[1].signal.aborted).toBe(false);

    await act(async () => calls[1].d.resolve('new'));
    await waitFor(() => expect(result.current.data).toBe('new'));
    await act(async () => calls[0].d.resolve('old'));
    expect(result.current.data).toBe('new');
    expect(result.current.loading).toBe(false);
  });

  it('a refresh tick aborts the request still in flight', async () => {
    const signals: AbortSignal[] = [];
    const pending = deferred<string>();
    const load = (signal: AbortSignal) => {
      signals.push(signal);
      return signals.length === 1 ? pending.promise : Promise.resolve('fresh');
    };
    const { result } = renderHook(() => useOthexData(load, [], 20));
    await waitFor(() => expect(signals.length).toBeGreaterThanOrEqual(2));
    expect(signals[0].aborted).toBe(true);
    await waitFor(() => expect(result.current.data).toBe('fresh'));
    await act(async () => pending.resolve('stale'));
    expect(result.current.data).toBe('fresh');
  });
});
