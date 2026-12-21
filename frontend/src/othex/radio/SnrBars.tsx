import { TONE_TEXT, type Tone } from '../ui';

/** Pure: 0-4 bars and a tone for a LoRa SNR in dB (decodes down to about -20 dB). */
export function snrLevel(snr: number | null | undefined): { bars: number; tone: Tone } {
  if (snr == null || !Number.isFinite(snr)) return { bars: 0, tone: 'off' };
  if (snr >= 6) return { bars: 4, tone: 'ok' };
  if (snr >= 0) return { bars: 3, tone: 'ok' };
  if (snr >= -7) return { bars: 2, tone: 'warn' };
  if (snr >= -14) return { bars: 1, tone: 'warn' };
  return { bars: 0, tone: 'off' };
}

/** Othex: four small signal bars plus the SNR in dB. */
export function SnrBars({
  snr,
  showValue = true,
}: {
  snr: number | null | undefined;
  showValue?: boolean;
}) {
  const { bars, tone } = snrLevel(snr);
  const text =
    snr == null || !Number.isFinite(snr) ? 'no SNR' : `${snr >= 0 ? '+' : ''}${snr.toFixed(1)} dB`;
  return (
    <span
      className="inline-flex items-center gap-1.5"
      data-testid="othex-snr-bars"
      data-bars={bars}
      aria-label={`Signal ${bars} of 4, ${text}`}
    >
      <span aria-hidden="true" className={`inline-flex items-end gap-[2px] ${TONE_TEXT[tone]}`}>
        {[0, 1, 2, 3].map((i) => (
          <span
            key={i}
            className={`w-[3px] rounded-sm bg-current ${i < bars ? '' : 'opacity-20'}`}
            style={{ height: `${4 + i * 3}px` }}
          />
        ))}
      </span>
      {showValue && <span className="font-mono text-xs text-muted-foreground">{text}</span>}
    </span>
  );
}
