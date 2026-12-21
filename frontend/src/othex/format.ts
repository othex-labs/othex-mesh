/** Othex: small display helpers shared by the network views. */

export const NODE_TYPE_LABELS: Record<number, string> = {
  0: 'Unknown',
  1: 'Client',
  2: 'Repeater',
  3: 'Room',
  4: 'Sensor',
};

export function nodeTypeLabel(type: number | null | undefined): string {
  return NODE_TYPE_LABELS[type ?? 0] ?? 'Unknown';
}

/** meshcore-open share string: <PUBKEYHEX:TYPE:NAME>. */
export function shareString(
  publicKey: string,
  type: number | null | undefined,
  name: string | null
) {
  const safeName = (name ?? '').replace(/[<>:\r\n]/g, ' ').trim();
  return `<${publicKey.toUpperCase()}:${type ?? 0}:${safeName}>`;
}

export function timeAgo(unixSeconds: number | null | undefined, now = Date.now() / 1000): string {
  if (!unixSeconds) return 'never';
  const s = Math.max(0, Math.round(now - unixSeconds));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return d === 1 ? '1 day ago' : `${d} days ago`;
}

export function formatDuration(secs: number | null | undefined): string {
  if (secs == null) return 'unknown';
  const d = Math.floor(secs / 86400);
  const h = Math.floor((secs % 86400) / 3600);
  const m = Math.floor((secs % 3600) / 60);
  if (d) return `${d} d ${h} h`;
  if (h) return `${h} h ${m} min`;
  return `${m} min`;
}

export function fmt(value: number | null | undefined, unit = '', digits = 0): string {
  if (value == null || Number.isNaN(value)) return 'unknown';
  return `${value.toFixed(digits)}${unit ? ` ${unit}` : ''}`;
}

export type SnrQuality = 'good' | 'fair' | 'poor' | 'unknown';

/** Same bands as the server: good at 5 dB or more, poor below -5 dB. */
export function snrQuality(snr: number | null | undefined): SnrQuality {
  if (snr == null) return 'unknown';
  if (snr >= 5) return 'good';
  if (snr >= -5) return 'fair';
  return 'poor';
}

/** Calm, colorblind-friendly link colors (teal / sand / rose / gray). */
export const QUALITY_COLORS: Record<SnrQuality, string> = {
  good: '#5fb3a1',
  fair: '#c9a95c',
  poor: '#c27c8a',
  unknown: '#6b6b72',
};

export const QUALITY_LABELS: Record<SnrQuality, string> = {
  good: 'Good (5 dB or more)',
  fair: 'Fair (-5 to 5 dB)',
  poor: 'Poor (below -5 dB)',
  unknown: 'No signal reading',
};

export function shortKey(key: string | null | undefined, len = 8): string {
  return key ? key.slice(0, len).toUpperCase() : '?';
}
