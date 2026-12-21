import { useMemo, useState } from 'react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

import { putChannelOnRadio, useChannelSlots } from '../channelRadio';
import type { BotStatus } from './api';
import { encodeQr, qrPath } from './qr';

/** The link with its secret hidden ("secret=••••"). */
export function maskedLink(link: string): string {
  return link.replace(/(secret=)[0-9a-fA-F]+/, '$1••••••••');
}

/** The QR code as an inline SVG (dark modules on a light plate, so any app can scan it). */
export function QrCode({ text, size = 224 }: { text: string; size?: number }) {
  const qr = useMemo(() => {
    try {
      return encodeQr(text, 'M');
    } catch {
      return null;
    }
  }, [text]);
  if (!qr)
    return <p className="text-sm text-muted-foreground">The link is too long for a QR code.</p>;
  const dim = qr.size + 8;
  return (
    <svg
      role="img"
      aria-label="QR code for the private bot channel"
      width={size}
      height={size}
      viewBox={`0 0 ${dim} ${dim}`}
      shapeRendering="crispEdges"
      className="rounded-[10px]"
      data-testid="bot-qr"
    >
      <rect width={dim} height={dim} fill="#f4f4f5" />
      <path d={qrPath(qr, 4)} fill="#111113" />
    </svg>
  );
}

function useRadioLine(keyHex: string): { text: string; onRadio: boolean } {
  const map = useChannelSlots();
  const key = keyHex.toUpperCase();
  if (!map) return { text: 'Radio slots not known right now.', onRadio: false };
  const slot = map.slots[key];
  if (slot !== undefined) return { text: `On ${map.radio_label} in slot ${slot}.`, onRadio: true };
  if (!map.known) return { text: `${map.radio_label}: slots not read yet.`, onRadio: false };
  return { text: `Not on ${map.radio_label} yet.`, onRadio: false };
}

function RadioLine({ keyHex }: { keyHex: string }) {
  const line = useRadioLine(keyHex);
  return (
    <p className="text-xs text-muted-foreground" data-testid="bot-pc-radio">
      {line.text}
    </p>
  );
}

/**
 * Othex bot: the private channel's share sheet. QR code and link; the key is
 * shown only after an explicit tap; "Put on radio" goes through the shared
 * channel-slot flow (it reads the slots and asks first).
 */
export function PrivateChannelSheet({
  open,
  onOpenChange,
  status,
  onPut,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  status: BotStatus;
  /** Called after Put on radio, so the page can refresh what is on the radio. */
  onPut?: () => void;
}) {
  const pc = status.private_channel;
  const [reveal, setReveal] = useState(false);
  const [copied, setCopied] = useState(false);
  const [putting, setPutting] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(pc.link);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const put = async () => {
    setPutting(true);
    try {
      await putChannelOnRadio({ key: pc.key_hex.toUpperCase(), name: pc.name, is_hashtag: false });
    } finally {
      setPutting(false);
      onPut?.();
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o) setReveal(false);
        onOpenChange(o);
      }}
    >
      <DialogContent className="max-h-[90dvh] max-w-md overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="font-normal">Share {pc.name}</DialogTitle>
          <DialogDescription>
            Scan the code with a MeshCore app, or send the link. Anyone with it can use the bot
            here.
          </DialogDescription>
        </DialogHeader>
        {pc.link ? (
          <div className="flex flex-col items-center gap-3">
            <QrCode text={pc.link} />
            <p
              className="w-full break-all rounded-[10px] bg-muted px-3 py-2 font-mono text-xs text-foreground"
              data-testid="bot-pc-link"
            >
              {reveal ? pc.link : maskedLink(pc.link)}
            </p>
            {reveal ? (
              <p className="w-full text-xs text-muted-foreground" data-testid="bot-pc-key">
                Secret key:{' '}
                <span className="break-all font-mono text-foreground">{pc.key_hex}</span>
              </p>
            ) : null}
            <RadioLine keyHex={pc.key_hex} />
            <div className="flex w-full flex-wrap gap-2">
              <Button
                type="button"
                className="min-h-[44px] font-normal"
                onClick={() => void copy()}
              >
                {copied ? 'Copied' : 'Copy link'}
              </Button>
              <Button
                type="button"
                variant="secondary"
                className="min-h-[44px] font-normal"
                onClick={() => setReveal((r) => !r)}
              >
                {reveal ? 'Hide key' : 'Show key'}
              </Button>
              <Button
                type="button"
                variant="secondary"
                className="min-h-[44px] font-normal"
                disabled={putting || status.read_only}
                onClick={() => void put()}
              >
                Put on radio
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No key yet. Make one first.</p>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** One line for the section: where the private channel stands. */
export function PrivateChannelRadio({ keyHex }: { keyHex: string }) {
  return <RadioLine keyHex={keyHex} />;
}
