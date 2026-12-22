import { cn } from '@/lib/utils';
import { TONE_TEXT, type Tone } from './tone';

export interface SparklineProps {
  /** Data points, oldest first. Non-finite values are skipped. */
  values: readonly number[];
  width?: number;
  height?: number;
  tone?: Tone;
  /** Accessible description, e.g. "Packets per minute, last hour". */
  label?: string;
  className?: string;
}

/** Build the SVG points string. Exported for tests. */
export function sparklinePoints(values: readonly number[], width: number, height: number): string {
  const data = values.filter((v) => Number.isFinite(v));
  if (data.length === 0) return '';
  const pad = 1.5;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min;
  const innerH = Math.max(0, height - pad * 2);
  const y = (v: number) => (span === 0 ? height / 2 : pad + innerH - ((v - min) / span) * innerH);
  if (data.length === 1) {
    const yy = y(data[0]).toFixed(1);
    return `0,${yy} ${width},${yy}`;
  }
  const step = width / (data.length - 1);
  return data.map((v, i) => `${(i * step).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
}

/** Othex UI: a tiny inline SVG trend line (no chart library). */
export function Sparkline({
  values,
  width = 80,
  height = 24,
  tone = 'info',
  label,
  className,
}: SparklineProps) {
  const points = sparklinePoints(values, width, height);
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      className={cn('max-w-full shrink overflow-visible', TONE_TEXT[tone], className)}
    >
      {points ? (
        <polyline
          points={points}
          fill="none"
          stroke="currentColor"
          strokeWidth={1.5}
          strokeLinecap="round"
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />
      ) : null}
    </svg>
  );
}
