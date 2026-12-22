import { beforeEach, describe, expect, it, vi } from 'vitest';

const toastMock = vi.fn();
vi.mock('../../components/ui/sonner', () => ({ toast: (...a: unknown[]) => toastMock(...a) }));

import { showNodeWatchToast, span } from '../nodeWatch';

const KEY = 'dd44' + '0'.repeat(60);

describe('watch toasts (1.2.0)', () => {
  beforeEach(() => toastMock.mockReset());

  it('says a favorite went quiet and opens its page', () => {
    showNodeWatchToast({
      public_key: KEY,
      name: 'Tide Gauge',
      state: 'quiet',
      silent_for_s: 10800,
    });
    expect(toastMock).toHaveBeenCalledTimes(1);
    const [title, opts] = toastMock.mock.calls[0];
    expect(title).toBe('Tide Gauge went quiet');
    expect(opts.description).toBe('Not heard for 3 h.');
    expect(opts.id).toBe('othex-node-dd440000');
    opts.action.onClick();
    expect(window.location.hash).toBe(`#othex/node/${KEY}`);
  });

  it('says it is back; a nameless node gets its short key', () => {
    showNodeWatchToast({ public_key: KEY, name: null, state: 'back', quiet_for_s: 600 });
    expect(toastMock.mock.calls[0][0]).toBe('Node dd440000 is back');
    expect(toastMock.mock.calls[0][1].description).toBe(
      'Heard again; it had gone quiet 10 min ago.'
    );
  });

  it('ignores anything malformed', () => {
    showNodeWatchToast(null);
    showNodeWatchToast({ public_key: 'zz', state: 'quiet' });
    showNodeWatchToast({ public_key: KEY, state: 'gone' });
    expect(toastMock).not.toHaveBeenCalled();
  });

  it('spans', () => {
    expect(span(30)).toBe('1 min');
    expect(span(3 * 86400)).toBe('3 days');
  });
});
