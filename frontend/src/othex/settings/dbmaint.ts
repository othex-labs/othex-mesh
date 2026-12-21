/** Othex: what a database cleanup would remove (GET /api/othex/maintenance/preview). */

export interface CleanupSpan {
  count: number;
  /** Unix seconds, or null when nothing matches. */
  oldest: number | null;
  newest: number | null;
}

export interface CleanupPreview {
  days: number;
  cutoff: number;
  undecrypted: CleanupSpan;
  linked: CleanupSpan;
}

export async function fetchCleanupPreview(days: number): Promise<CleanupPreview> {
  const res = await fetch(`./api/othex/maintenance/preview?days=${encodeURIComponent(days)}`, {
    headers: { Accept: 'application/json' },
  });
  if (!res.ok) throw new Error(`Preview failed (${res.status})`);
  return (await res.json()) as CleanupPreview;
}

function day(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

/** "1,204 packets, from Mar 2, 2026 to Mar 9, 2026" (or a single day). */
export function describeSpan(span: CleanupSpan): string {
  const count = `${span.count.toLocaleString()} packet${span.count === 1 ? '' : 's'}`;
  if (!span.count || span.oldest === null || span.newest === null) return count;
  const from = day(span.oldest);
  const to = day(span.newest);
  return from === to ? `${count}, all from ${from}` : `${count}, from ${from} to ${to}`;
}
