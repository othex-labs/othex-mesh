import { useEffect, useMemo, useRef, type ReactNode } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { Lock, Radio } from 'lucide-react';

import type { Channel, RawPacket } from '../types';
import { getRawPacketObservationKey } from '../utils/rawPacketIdentity';
import { createDecoderOptions } from '../utils/rawPacketInspector';
import {
  createRawPacketDecodeCache,
  type RawPacketDecodeCache,
  type RawPacketRowInfo,
} from '../utils/rawPacketFeed';
import { EmptyState } from '@/othex/ui';
import { QUALITY_COLORS, snrQuality } from '@/othex/format';
import { cn } from '@/lib/utils';

interface RawPacketListProps {
  packets: RawPacket[];
  channels?: Channel[];
  onPacketClick?: (packet: RawPacket) => void;
  /** When true (default), the feed sticks to the newest packet. */
  autoScroll?: boolean;
  /** Shared decode cache; when absent the list builds its own from `channels`. */
  decodeCache?: RawPacketDecodeCache;
  /** Shown when `packets` is empty. Defaults to "Waiting for traffic". */
  emptyState?: ReactNode;
}

/** Starting guess for a row before it is measured (two text lines, plus hex on wider screens). */
const ESTIMATED_ROW_HEIGHT = 76;
/** Used when the viewport measures zero (before layout, hidden pane, tests). */
const FALLBACK_VIEWPORT_HEIGHT = 600;
const ROW_GAP = 8;
const LIST_PADDING = 12;

const TYPE_LABELS: Record<string, string> = {
  Advert: 'Advert',
  GroupText: 'Channel',
  TextMessage: 'Direct',
  Ack: 'Ack',
  Request: 'Request',
  Response: 'Response',
  Trace: 'Trace',
  Path: 'Path',
  Control: 'Control',
  Unknown: 'Other',
};

function formatTime(timestamp: number): string {
  const date = new Date(timestamp * 1000);
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

// Route type badge color
function getRouteTypeColor(routeType: string): string {
  switch (routeType) {
    case 'Flood':
      return 'bg-info/15 text-info';
    case 'Direct':
      return 'bg-success/15 text-success';
    case 'TransportFlood':
      return 'bg-purple-500/15 text-purple-300';
    case 'TransportDirect':
      return 'bg-orange-500/15 text-orange-300';
    default:
      return 'bg-muted text-muted-foreground';
  }
}

// Short route type label
function getRouteTypeLabel(routeType: string): string {
  switch (routeType) {
    case 'Flood':
      return 'F';
    case 'Direct':
      return 'D';
    case 'TransportFlood':
      return 'TF';
    case 'TransportDirect':
      return 'TD';
    default:
      return '?';
  }
}

function SignalInfo({ packet }: { packet: RawPacket }) {
  const snr = packet.snr ?? null;
  const rssi = packet.rssi ?? null;
  if (snr === null && rssi === null) {
    return <span className="shrink-0">No signal reading</span>;
  }
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 tabular-nums">
      {snr !== null ? (
        <>
          <span
            aria-hidden="true"
            className="inline-block h-2 w-2 rounded-full"
            style={{ backgroundColor: QUALITY_COLORS[snrQuality(snr)] }}
          />
          <span>SNR {snr.toFixed(1)} dB</span>
        </>
      ) : null}
      {rssi !== null ? <span>RSSI {rssi} dBm</span> : null}
    </span>
  );
}

function PacketRowContent({ packet, info }: { packet: RawPacket; info: RawPacketRowInfo }) {
  return (
    <>
      {/* Summary first: type, sender, time */}
      <div className="flex min-w-0 items-center gap-2">
        <span className="shrink-0 rounded-md bg-surface-3 px-1.5 py-0.5 text-xs text-foreground">
          {TYPE_LABELS[info.payloadType] ?? info.payloadType}
        </span>
        <span className="min-w-0 truncate text-sm text-foreground">
          {info.sender ?? 'Unknown sender'}
        </span>
        <span className="ml-auto shrink-0 text-xs tabular-nums text-muted-foreground">
          {formatTime(packet.timestamp)}
        </span>
      </div>

      {/* Signal, route and the decoded summary. Below 480 px: three lines, the
          summary on line two and signal, route and lock on line three. */}
      <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground min-[480px]:flex-nowrap">
        <SignalInfo packet={packet} />
        <span
          className={cn(
            'shrink-0 rounded px-1.5 py-0.5 font-mono text-[0.625rem]',
            getRouteTypeColor(info.routeType)
          )}
          title={info.routeType}
        >
          {getRouteTypeLabel(info.routeType)}
        </span>
        {!packet.decrypted && (
          <>
            <Lock aria-hidden="true" className="h-3 w-3 shrink-0" />
            <span className="sr-only">Encrypted</span>
          </>
        )}
        <span
          data-testid="packet-row-summary"
          className={cn(
            'min-w-0 truncate max-[479px]:order-first max-[479px]:basis-full max-[479px]:text-sm',
            packet.decrypted ? 'text-primary' : 'max-[479px]:text-foreground'
          )}
        >
          {info.summary}
        </span>
      </div>

      {/* Raw hex: wider screens only; the detail view always has it */}
      <div className="mt-1.5 hidden break-all font-mono text-[0.625rem] leading-snug text-faint line-clamp-2 sm:block">
        {packet.data.toUpperCase()}
      </div>
    </>
  );
}

export function RawPacketList({
  packets,
  channels,
  onPacketClick,
  autoScroll = true,
  decodeCache,
  emptyState,
}: RawPacketListProps) {
  const listRef = useRef<HTMLDivElement>(null);
  const cache = useMemo(
    () => decodeCache ?? createRawPacketDecodeCache(createDecoderOptions(channels)),
    [channels, decodeCache]
  );

  // Oldest first. Each packet is decoded once (cache), not on every new arrival.
  const rows = useMemo(
    () =>
      [...packets]
        .sort((a, b) => a.timestamp - b.timestamp)
        .map((packet) => ({ packet, info: cache.get(packet) })),
    [cache, packets]
  );

  /**
   * Only the visible window of rows is mounted, so a full 500-packet buffer costs a
   * screenful of rows per repaint. Heights are measured; the estimate is a first guess.
   */
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => listRef.current,
    estimateSize: () => ESTIMATED_ROW_HEIGHT,
    overscan: 8,
    paddingStart: LIST_PADDING,
    paddingEnd: LIST_PADDING,
    gap: ROW_GAP,
    getItemKey: (index) => {
      const row = rows[index];
      return row ? getRawPacketObservationKey(row.packet) : `__idx:${index}`;
    },
    measureElement: (element) => element.getBoundingClientRect().height || ESTIMATED_ROW_HEIGHT,
    observeElementRect: (instance, cb) => {
      const element = instance.scrollElement;
      if (!element) return;
      const report = () => {
        const rect = element.getBoundingClientRect();
        cb({ width: rect.width, height: rect.height || FALLBACK_VIEWPORT_HEIGHT });
      };
      report();
      const observer = new ResizeObserver(report);
      observer.observe(element);
      return () => observer.disconnect();
    },
  });
  const totalSize = virtualizer.getTotalSize();

  // Stick to the newest packet while autoscroll is on. Toggling it back on also jumps to
  // the bottom immediately; re-pinned when measured rows change the total height.
  useEffect(() => {
    if (autoScroll && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [packets, autoScroll, totalSize]);

  if (packets.length === 0) {
    return (
      <div className="h-full overflow-y-auto [contain:layout_paint]">
        {emptyState ?? (
          <EmptyState icon={<Radio className="h-8 w-8" />} text="Waiting for traffic" />
        )}
      </div>
    );
  }

  const rowClassName = cn(
    'block w-full min-h-11 rounded-othex bg-surface-2 px-3 py-2 text-left',
    onPacketClick &&
      'cursor-pointer transition-colors hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
  );

  return (
    <div className="h-full overflow-y-auto px-3 [contain:layout_paint]" ref={listRef}>
      <div className="relative w-full" style={{ height: totalSize }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          if (!row) return null;
          const { packet, info } = row;
          return (
            <div
              key={item.key}
              data-index={item.index}
              ref={virtualizer.measureElement}
              className="absolute left-0 top-0 w-full"
              style={{ transform: `translateY(${item.start}px)` }}
            >
              {onPacketClick ? (
                <button
                  type="button"
                  onClick={() => onPacketClick(packet)}
                  className={rowClassName}
                >
                  <PacketRowContent packet={packet} info={info} />
                </button>
              ) : (
                <div className={rowClassName}>
                  <PacketRowContent packet={packet} info={info} />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
