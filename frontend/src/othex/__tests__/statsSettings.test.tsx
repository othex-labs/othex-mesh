import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  settings: vi.fn(),
  saveSettings: vi.fn(),
  diagnostics: vi.fn(),
}));

vi.mock('../stats/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../stats/api')>();
  return { ...real, statsApi: { ...real.statsApi, ...mocks } };
});

import {
  DiagnosticsView,
  diagnosticsRows,
  KeepRawRecords,
  resetKeepRawRecordsForTests,
} from '../stats/StatsSettings';
import type { Diagnostics, StatsSettings } from '../stats/api';

const CAPTURE = { offered: 12, written: 12, dropped: 0, failed: 0, queued: 0, capturing: true };

const SETTINGS: StatsSettings = {
  obs_keep_days: 30,
  obs_keep_min: 1,
  obs_keep_max: 180,
  daily_keep_days: 400,
  dm_keep_days: 365,
  capture: CAPTURE,
};

const DIAG: Diagnostics = {
  generated_at: 1_800_000_000,
  capture: CAPTURE,
  tables: {
    observations: {
      count: 1200,
      oldest: 1_797_500_000,
      newest: 1_800_000_000,
      keep_days: 30,
      past_keep: 4,
    },
    daily: { count: 90, oldest: '2026-11-21', newest: '2026-12-20', keep_days: 400 },
  },
  obs_keep_days: 30,
  analyzer_lookups: false,
  contacts: { total: 5, by_type: { '1': 3, '2': 2 } },
  today: {
    heard: 4,
    packets: 40,
    hops_p50: 1,
    snr_p50: 5.5,
    top_carriers: [{ key: 'aa110000', carried: 3 }],
  },
};

beforeEach(() => {
  resetKeepRawRecordsForTests();
  mocks.settings.mockResolvedValue(SETTINGS);
  mocks.diagnostics.mockResolvedValue(DIAG);
});

afterEach(() => vi.clearAllMocks());

describe('Keep raw records', () => {
  it('saves a new number of days within 1 to 180', async () => {
    mocks.saveSettings.mockResolvedValue({ ...SETTINGS, obs_keep_days: 90 });
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    expect(input).toHaveValue(30);
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    fireEvent.change(input, { target: { value: '200' } });
    expect(save).toBeDisabled();
    expect(screen.getByText('Pick a whole number from 1 to 180.')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '90' } });
    expect(screen.getByText(/for 90 days/)).toBeInTheDocument();
    fireEvent.click(save);
    await waitFor(() => expect(mocks.saveSettings).toHaveBeenCalledWith(90));
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
  });

  it('a second save made while the first is on the way goes after it, and wins', async () => {
    const answers: Array<() => void> = [];
    const sent: number[] = [];
    mocks.saveSettings.mockImplementation(
      (days: number) =>
        new Promise((resolve) => {
          sent.push(days);
          answers.push(() => resolve({ ...SETTINGS, obs_keep_days: days }));
        })
    );
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    const form = input.closest('form')!;
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.submit(form);
    fireEvent.change(input, { target: { value: '60' } });
    fireEvent.submit(form); // Enter while the first save is on the way
    await waitFor(() => expect(sent).toEqual([1]));
    answers[0]();
    await waitFor(() => expect(sent).toEqual([1, 60])); // only after the first answered
    answers[1]();
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(input).toHaveValue(60);
  });

  it('saves made before Statistics was left and opened again go first, in order', async () => {
    const answers: Array<() => void> = [];
    const sent: number[] = [];
    let stored = 30;
    mocks.settings.mockImplementation(async () => ({ ...SETTINGS, obs_keep_days: stored }));
    mocks.saveSettings.mockImplementation(
      (days: number) =>
        new Promise((resolve) => {
          sent.push(days);
          answers.push(() => {
            stored = days;
            resolve({ ...SETTINGS, obs_keep_days: days });
          });
        })
    );
    const page = render(<KeepRawRecords />);
    let input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    fireEvent.change(input, { target: { value: '45' } });
    fireEvent.submit(input.closest('form')!);
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(sent).toEqual([45]));
    page.unmount(); // left Statistics, then opened it again
    render(<KeepRawRecords />);
    input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    fireEvent.change(input, { target: { value: '60' } });
    fireEvent.submit(input.closest('form')!);
    answers[0]();
    await waitFor(() => expect(sent).toEqual([45, 1]));
    answers[1]();
    await waitFor(() => expect(sent).toEqual([45, 1, 60]));
    answers[2]();
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(stored).toBe(60);
    expect(input).toHaveValue(60);
  });

  it('a save stored before a newer one failed is what the screen counts from', async () => {
    let kept = 30;
    mocks.settings.mockImplementation(async () => ({ ...SETTINGS, obs_keep_days: kept }));
    mocks.saveSettings.mockImplementation(async (days: number) => {
      if (days === 60) throw new Error('HTTP 503');
      kept = days;
      return { ...SETTINGS, obs_keep_days: days };
    });
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    const form = input.closest('form')!;
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.submit(form);
    fireEvent.change(input, { target: { value: '60' } });
    fireEvent.submit(form);
    expect(await screen.findByText('Could not save. Try again.')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '30' } }); // back to the number shown first
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled(); // the server keeps 1
  });

  it('a save whose answer was lost is read back, on a screen opened again too', async () => {
    let stored = 30;
    let lose: () => void = () => {};
    mocks.settings.mockImplementation(async () => ({ ...SETTINGS, obs_keep_days: stored }));
    mocks.saveSettings.mockImplementation(
      (days: number) =>
        new Promise((_resolve, reject) => {
          lose = () => {
            stored = days; // stored on the server, the answer lost on the way back
            reject(new Error('network'));
          };
        })
    );
    const page = render(<KeepRawRecords />);
    let input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mocks.saveSettings).toHaveBeenCalledWith(1));
    page.unmount(); // left Statistics and opened it again before the write was done
    render(<KeepRawRecords />);
    input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    expect(input).toHaveValue(30);
    lose();
    await waitFor(() => expect(input).toHaveValue(1));
    expect(screen.getByText(/for 1 day;/)).toBeInTheDocument();
  });

  it('a save whose answer and read-back were lost says so on every screen until the server answers', async () => {
    let stored = 30;
    let online = true;
    let lose: () => void = () => {};
    mocks.settings.mockImplementation(async () => {
      if (!online) throw new Error('network');
      return { ...SETTINGS, obs_keep_days: stored };
    });
    mocks.saveSettings.mockImplementation(
      (days: number) =>
        new Promise((_resolve, reject) => {
          lose = () => {
            stored = days; // stored on the server, then the line went down
            online = false;
            reject(new Error('network'));
          };
        })
    );
    const page = render(<KeepRawRecords />);
    let input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    fireEvent.change(input, { target: { value: '1' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mocks.saveSettings).toHaveBeenCalledWith(1));
    page.unmount();
    render(<KeepRawRecords />); // opened again before the write was done
    input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    expect(input).toHaveValue(30);
    vi.useFakeTimers();
    try {
      await act(async () => {
        lose();
      });
      await act(async () => {});
      expect(screen.getByText(/checking whether it saved/)).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000); // still down: asked again later
      });
      expect(screen.getByText(/checking whether it saved/)).toBeInTheDocument();
      online = true;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15000);
      });
      expect(input).toHaveValue(1);
      expect(screen.getByText('Saved.')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('a newer save that fails while an older read-back is on the way still says so', async () => {
    let kept = 30;
    const reads: ((v: StatsSettings | Error) => void)[] = [];
    mocks.settings.mockImplementationOnce(async () => ({ ...SETTINGS, obs_keep_days: kept }));
    mocks.settings.mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          reads.push((v) => (v instanceof Error ? reject(v) : resolve(v)));
        })
    );
    mocks.saveSettings.mockImplementation(async (days: number) => {
      if (days === 1) kept = 1; // stored, the answer lost
      throw new Error(days === 1 ? 'network' : 'HTTP 503');
    });
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    const form = input.closest('form')!;
    vi.useFakeTimers();
    try {
      fireEvent.change(input, { target: { value: '1' } });
      await act(async () => {
        fireEvent.submit(form);
      });
      await act(async () => {
        reads[0](new Error('network')); // the read-back gets no answer either
      });
      expect(screen.getByText(/checking whether it saved/)).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000); // asked again; this read hangs
      });
      expect(reads).toHaveLength(2);
      fireEvent.change(input, { target: { value: '2' } });
      await act(async () => {
        fireEvent.submit(form); // refused; its own read-back goes out
      });
      expect(reads).toHaveLength(3);
      await act(async () => {
        reads[1]({ ...SETTINGS, obs_keep_days: kept }); // the older read answers first
      });
      await act(async () => {
        reads[2]({ ...SETTINGS, obs_keep_days: kept });
      });
      expect(screen.getByText('Could not save. Try again.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("an older save's retry never stops a newer one's, and a number typed since is not called saved", async () => {
    let kept = 30;
    let online = false;
    const held: (() => void)[] = [];
    mocks.settings.mockImplementationOnce(async () => ({ ...SETTINGS, obs_keep_days: kept }));
    mocks.settings.mockImplementation(async () => {
      if (held.length === 0 && reads45 === 1) {
        reads45 += 1;
        await new Promise<void>((r) => held.push(r)); // the 45-day save's retry, held
        throw new Error('network');
      }
      if (!online) throw new Error('network');
      return { ...SETTINGS, obs_keep_days: kept };
    });
    let reads45 = 0;
    mocks.saveSettings.mockImplementation(async (days: number) => {
      kept = days; // stored, every answer lost
      throw new Error('network');
    });
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    const form = input.closest('form')!;
    vi.useFakeTimers();
    try {
      fireEvent.change(input, { target: { value: '45' } });
      await act(async () => {
        fireEvent.submit(form);
      });
      reads45 = 1;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000); // its retry goes out and is held
      });
      expect(held).toHaveLength(1);
      fireEvent.change(input, { target: { value: '1' } });
      await act(async () => {
        fireEvent.submit(form); // answer and read-back lost too
      });
      await act(async () => {
        held[0](); // the older retry fails now
      });
      fireEvent.change(input, { target: { value: '60' } }); // typed while it checks
      online = true;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(80000);
      });
      expect(screen.queryByText('Saved.')).toBeNull(); // the box says 60; 1 is kept
      expect(screen.queryByText(/checking whether it saved/)).toBeNull();
      expect(screen.getByText(/older ones are pruned/)).toBeInTheDocument();
      fireEvent.change(input, { target: { value: '30' } });
      expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled(); // the server keeps 1
    } finally {
      vi.useRealTimers();
    }
  });

  it("an older save's late read-back never stands for a newer save sent since", async () => {
    let kept = 30;
    let online = false;
    let reads = 0;
    const held: (() => void)[] = [];
    mocks.settings.mockImplementationOnce(async () => ({ ...SETTINGS, obs_keep_days: kept }));
    mocks.settings.mockImplementation(async () => {
      reads += 1;
      if (reads === 2) {
        const seen = kept; // read while 45 was kept, its answer held
        await new Promise<void>((r) => held.push(r));
        return { ...SETTINGS, obs_keep_days: seen };
      }
      if (!online) throw new Error('network');
      return { ...SETTINGS, obs_keep_days: kept };
    });
    mocks.saveSettings.mockImplementation(async (days: number) => {
      kept = days; // stored, every answer lost
      throw new Error('network');
    });
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    const form = input.closest('form')!;
    vi.useFakeTimers();
    try {
      fireEvent.change(input, { target: { value: '45' } });
      await act(async () => {
        fireEvent.submit(form);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000); // its retry reads 45 and is held
      });
      expect(held).toHaveLength(1);
      fireEvent.change(input, { target: { value: '1' } });
      await act(async () => {
        fireEvent.submit(form); // stored; answer and read-back lost
      });
      await act(async () => {
        held[0](); // the older read answers 45 now; the server keeps 1
      });
      online = true;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(80000);
      });
      expect(screen.queryByText(/checking whether it saved/)).toBeNull();
      expect(screen.getByText('Saved.')).toBeInTheDocument();
      fireEvent.change(input, { target: { value: '45' } });
      expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('a number typed while a save is on the way stays in the box', async () => {
    let answer: (s: StatsSettings) => void = () => {};
    mocks.saveSettings.mockImplementation(() => new Promise<StatsSettings>((r) => (answer = r)));
    render(<KeepRawRecords />);
    const input = await screen.findByRole('spinbutton', { name: /Keep raw records/ });
    fireEvent.change(input, { target: { value: '1' } });
    await act(async () => {
      fireEvent.submit(input.closest('form')!);
    });
    fireEvent.change(input, { target: { value: '60' } });
    await act(async () => {
      answer({ ...SETTINGS, obs_keep_days: 1 });
    });
    expect(input).toHaveValue(60);
    expect(screen.queryByText('Saved.')).toBeNull();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });

  it('says so quietly when the server has no such setting', async () => {
    mocks.settings.mockResolvedValue({ contact_count: 3 });
    render(<KeepRawRecords />);
    expect(await screen.findByText(/not available on this server/)).toBeInTheDocument();
  });
});

describe('Stats diagnostics', () => {
  it('loads only when asked, lists the snapshot and copies it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    render(<DiagnosticsView />);
    expect(mocks.diagnostics).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Show diagnostics' }));
    const view = await screen.findByTestId('othex-diagnostics');
    await waitFor(() => expect(view).toHaveTextContent('Raw records'));
    expect(view).toHaveTextContent('1,200');
    expect(view).toHaveTextContent('4 due to prune');
    expect(view).toHaveTextContent('5 (3 companions, 2 repeaters)');
    fireEvent.click(screen.getByRole('button', { name: 'Copy diagnostics' }));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    expect(JSON.parse(writeText.mock.calls[0][0])).toEqual(DIAG);
    expect(await screen.findByText('Copied.')).toBeInTheDocument();
  });

  it('notes when the stats tables do not exist yet', () => {
    const rows = diagnosticsRows({ ...DIAG, tables: null });
    expect(rows.find((r) => r.label === 'Stats tables')?.value).toBe('not created yet');
  });
});
