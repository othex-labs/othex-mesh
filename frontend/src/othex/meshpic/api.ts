// Othex: talk to this app's meshpic upload proxy (/api/othex/meshpic). The
// browser never sends images to meshpic.org itself.

const BASE = './api/othex/meshpic';

export const RETENTION_CHOICES: { hours: number; label: string; short: string }[] = [
  { hours: 1, label: '1 hour', short: '1 h' },
  { hours: 6, label: '6 hours', short: '6 h' },
  { hours: 24, label: '1 day', short: '1 day' },
  { hours: 72, label: '3 days', short: '3 days' },
  { hours: 168, label: '7 days', short: '7 days' },
];
export const DEFAULT_RETENTION_HOURS = 24;

export function retentionLabel(hours: number): string {
  return RETENTION_CHOICES.find((c) => c.hours === hours)?.label ?? `${hours} hours`;
}

export type MeshpicErrorKind = 'too-big' | 'type' | 'rate' | 'offline' | 'down' | 'other';

export class MeshpicApiError extends Error {
  kind: MeshpicErrorKind;
  status: number;
  constructor(kind: MeshpicErrorKind, message: string, status = 0) {
    super(message);
    this.name = 'MeshpicApiError';
    this.kind = kind;
    this.status = status;
  }
}

export interface UploadResult {
  short_id: string;
  link: string;
  expires_at: string | null;
  retention_hours: number;
  retention_applied: boolean;
  bytes: number;
}

export interface MyUpload {
  short_id: string;
  link: string;
  expires_at: string | null;
  retention_hours: number | null;
  image_count: number;
  view_count: number | null;
}

function kindFor(status: number): MeshpicErrorKind {
  if (status === 413) return 'too-big';
  if (status === 415 || status === 422 || status === 400) return 'type';
  if (status === 429) return 'rate';
  if (status === 502 || status === 503 || status === 504) return 'down';
  return 'other';
}

const FALLBACK: Record<MeshpicErrorKind, string> = {
  'too-big': 'The image is too large (max 10 MB).',
  type: 'Only JPG, PNG, GIF and WebP images can be sent.',
  rate: 'Too many uploads. Try again later.',
  offline: 'No connection to the app. The image was not uploaded.',
  down: 'meshpic.org is not answering. Try again later.',
  other: 'The upload did not work.',
};

async function call<T>(path: string, init: RequestInit): Promise<T> {
  if (typeof navigator !== 'undefined' && navigator.onLine === false) {
    throw new MeshpicApiError('offline', FALLBACK.offline);
  }
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...init,
      credentials: 'same-origin',
      headers: { Accept: 'application/json', ...(init.headers ?? {}) },
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    throw new MeshpicApiError('offline', FALLBACK.offline);
  }
  if (!res.ok) {
    const kind = kindFor(res.status);
    let detail = '';
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
    } catch {
      // no JSON answer
    }
    throw new MeshpicApiError(kind, detail || FALLBACK[kind], res.status);
  }
  return (await res.json()) as T;
}

export function uploadImage(
  blob: Blob,
  retentionHours: number,
  signal?: AbortSignal
): Promise<UploadResult> {
  return call<UploadResult>(`/upload?retention_hours=${encodeURIComponent(retentionHours)}`, {
    method: 'POST',
    body: blob,
    headers: { 'Content-Type': blob.type },
    signal,
  });
}

export async function listUploads(
  signal?: AbortSignal
): Promise<{ uploads: MyUpload[]; truncated: boolean }> {
  const body = await call<{ uploads?: MyUpload[]; truncated?: boolean }>('/uploads', {
    method: 'GET',
    signal,
  });
  return {
    uploads: Array.isArray(body.uploads) ? body.uploads : [],
    truncated: body.truncated === true,
  };
}

/** deleted: meshpic confirmed it. gone: meshpic did not find it in this app's session. */
export function deleteUpload(shortId: string): Promise<{ deleted: boolean; gone: boolean }> {
  return call(`/uploads/${encodeURIComponent(shortId)}`, { method: 'DELETE' });
}

/** "in 5 hours", "in 2 days", "in 12 min", "expired". */
export function expiresIn(iso: string | null, now = Date.now()): string {
  if (!iso) return 'unknown';
  const when = Date.parse(iso);
  if (Number.isNaN(when)) return 'unknown';
  const mins = Math.round((when - now) / 60000);
  if (mins <= 0) return 'expired';
  if (mins < 60) return `in ${mins} min`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `in ${hours} hour${hours === 1 ? '' : 's'}`;
  const days = Math.round(hours / 24);
  return `in ${days} days`;
}
