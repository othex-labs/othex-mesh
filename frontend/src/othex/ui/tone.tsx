/** Othex UI: the four calm tones shared by pills, tiles, banners and sparklines. */
export type Tone = 'ok' | 'warn' | 'off' | 'info';

/** Small dot color per tone (background). */
export const TONE_DOT: Record<Tone, string> = {
  ok: 'bg-[hsl(var(--ox-tone-ok))]',
  warn: 'bg-[hsl(var(--ox-tone-warn))]',
  off: 'bg-[hsl(var(--ox-tone-off))]',
  info: 'bg-[hsl(var(--ox-tone-info))]',
};

/** Text color per tone (for values and sparkline strokes). */
export const TONE_TEXT: Record<Tone, string> = {
  ok: 'text-[hsl(var(--ox-tone-ok))]',
  warn: 'text-[hsl(var(--ox-tone-warn))]',
  off: 'text-[hsl(var(--ox-tone-off))]',
  info: 'text-[hsl(var(--ox-tone-info))]',
};

export function ToneDot({ tone, className }: { tone: Tone; className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-tone={tone}
      className={`inline-block h-2 w-2 shrink-0 rounded-full ${TONE_DOT[tone]} ${className ?? ''}`}
    />
  );
}
