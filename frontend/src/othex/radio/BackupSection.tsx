import { useEffect, useMemo, useRef, useState } from 'react';
import { Copy, Download, Eye } from 'lucide-react';

import { Button } from '../../components/ui/button';
import { toast } from '../../components/ui/sonner';
import type { ConfirmRequest } from '../ConfirmDialog';
import { encodeQr, qrPath } from '../qr';
import { Hint } from './bits';
import { radioApi, type RadioBackup } from './radioApi';

async function copy(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(`${what} copied`);
  } catch {
    toast.error('Could not copy', { description: 'Select the text and copy it by hand.' });
  }
}

/** A QR code drawn as SVG (dark on light so any camera reads it). */
export function QrSvg({ text, label }: { text: string; label: string }) {
  const qr = useMemo(() => {
    try {
      return encodeQr(text);
    } catch {
      return null;
    }
  }, [text]);
  if (!qr) return null;
  const dim = qr.size + 8;
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${dim} ${dim}`}
      shapeRendering="crispEdges"
      className="h-48 w-48 rounded-[10px]"
      data-testid="othex-qr"
    >
      <rect width={dim} height={dim} fill="#ffffff" />
      <path d={qrPath(qr)} fill="#000000" />
    </svg>
  );
}

function backupFileName(now = new Date(), withKeys = false): string {
  const d = now.toISOString().slice(0, 10).replace(/-/g, '');
  return `othex-radio-backup-${d}${withKeys ? '-with-channel-keys' : ''}.json`;
}

const REVEAL_FALLBACK_SECS = 30;

function download(data: RadioBackup, withKeys: boolean) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = backupFileName(new Date(), withKeys);
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * Othex: a copy of what the radio holds (no restore), its share link with a QR
 * code, and two secrets behind their own confirms: the channel keys (links and
 * a download with keys) and the private key for 30 seconds.
 */
export function BackupSection({
  radioName,
  confirm,
  device,
}: {
  radioName: string;
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  /** Public key of the radio the page shows; the reveal and the channel keys are bound to it. */
  device: string | null;
}) {
  const [backup, setBackup] = useState<RadioBackup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [withKeys, setWithKeys] = useState<RadioBackup | null>(null);
  const [linksBusy, setLinksBusy] = useState(false);
  const [linksMsg, setLinksMsg] = useState<string | null>(null);
  const [key, setKey] = useState<string | null>(null);
  const [left, setLeft] = useState(0);
  const [keyBusy, setKeyBusy] = useState(false);
  const [keyMsg, setKeyMsg] = useState<string | null>(null);
  const timer = useRef<number | null>(null);
  // Bumped on hide and unmount: an answer that arrives later is thrown away.
  const keyGen = useRef(0);
  const linksGen = useRef(0);

  useEffect(() => {
    const ctrl = new AbortController();
    radioApi
      .backup(ctrl.signal)
      .then(setBackup)
      .catch((err: unknown) => {
        if (!ctrl.signal.aborted) setError(err instanceof Error ? err.message : String(err));
      });
    return () => ctrl.abort();
  }, []);

  const stopTimer = () => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };

  // the key and the channel keys never outlive the section
  useEffect(
    () => () => {
      keyGen.current += 1;
      linksGen.current += 1;
      stopTimer();
    },
    []
  );

  const hideKey = () => {
    keyGen.current += 1;
    stopTimer();
    setKey(null);
    setLeft(0);
  };

  const hideLinks = () => {
    linksGen.current += 1;
    setWithKeys(null);
  };

  const showLinks = async () => {
    setLinksMsg(null);
    if (!device) {
      setLinksMsg('The radio did not say which radio it is, so its keys are not shown. Try again.');
      return;
    }
    const ok = await confirm({
      title: `Show the channel keys of ${radioName}?`,
      sends:
        'This shows a link for each channel slot and lets you download the backup with the channel keys. Anyone with a link or the file can read that channel. Nothing is sent on air.',
      confirmLabel: 'Show channel keys',
    });
    if (!ok) return;
    const gen = ++linksGen.current;
    setLinksBusy(true);
    try {
      const res = await radioApi.backupExport(device);
      if (gen === linksGen.current) setWithKeys(res);
    } catch (err) {
      if (gen === linksGen.current)
        setLinksMsg(err instanceof Error ? err.message : 'The channel keys could not be read.');
    } finally {
      setLinksBusy(false);
    }
  };

  const reveal = async () => {
    if (keyBusy || key) return;
    setKeyMsg(null);
    if (!device) {
      setKeyMsg('The radio did not say which radio it is, so its key is not shown. Try again.');
      return;
    }
    const ok = await confirm({
      title: `Show the private key of ${radioName}?`,
      sends: `Anyone who sees or copies this key can act as this radio (public key ${device.slice(0, 12)}...). It is shown here for 30 seconds and is not in the backup file. Nothing is sent on air.`,
      confirmLabel: 'Show for 30 s',
    });
    if (!ok) return;
    const gen = ++keyGen.current;
    setKeyBusy(true);
    try {
      const res = await radioApi.revealPrivateKey(device);
      if (gen !== keyGen.current) return;
      const secs = res.reveal_secs || REVEAL_FALLBACK_SECS;
      stopTimer();
      setKey(res.private_key);
      setLeft(secs);
      const until = Date.now() + secs * 1000;
      timer.current = window.setInterval(() => {
        const s = Math.ceil((until - Date.now()) / 1000);
        if (s <= 0) hideKey();
        else setLeft(s);
      }, 250);
    } catch (err) {
      if (gen === keyGen.current)
        setKeyMsg(err instanceof Error ? err.message : 'The key could not be read.');
    } finally {
      setKeyBusy(false);
    }
  };

  if (error) return <Hint>{error}</Hint>;
  if (!backup) return <Hint>Reading what the server holds for this radio...</Hint>;

  const withShare = (withKeys?.channel_slots ?? []).filter((c) => c.share);
  return (
    <div className="space-y-4" data-testid="othex-radio-backup">
      <div className="space-y-2">
        <Hint>
          {backup.channel_slots.length} channel slot{backup.channel_slots.length === 1 ? '' : 's'}{' '}
          and {backup.contacts.length} contact{backup.contacts.length === 1 ? '' : 's'}, from the
          server's last read. The private key and the channel keys are not in this file. There is no
          restore from here.
        </Hint>
        <Button className="min-h-[44px] font-normal" onClick={() => download(backup, false)}>
          <Download className="mr-2 h-4 w-4" aria-hidden="true" />
          Download backup (JSON)
        </Button>
      </div>

      {backup.share && (
        <div className="space-y-2 rounded-[10px] bg-surface-2 p-3" data-testid="othex-radio-share">
          <p className="text-sm text-foreground">Share {backup.device.name ?? radioName}</p>
          <Hint>Scan with the MeshCore app to add this radio as a contact.</Hint>
          <QrSvg text={backup.share} label={`QR code to add ${backup.device.name ?? radioName}`} />
          <p className="break-all font-mono text-xs text-muted-foreground select-text">
            {backup.share}
          </p>
          <Button
            variant="secondary"
            className="min-h-[44px] font-normal"
            onClick={() => void copy(backup.share as string, 'Share link')}
          >
            <Copy className="mr-2 h-4 w-4" aria-hidden="true" />
            Copy link
          </Button>
        </div>
      )}

      <div className="space-y-2" data-testid="othex-channel-keys">
        <p className="text-sm text-foreground">Channel keys</p>
        {withKeys ? (
          <>
            <Hint>
              Each link carries the channel key: share it only with people who may read it.
            </Hint>
            {withShare.length > 0 ? (
              <ul className="space-y-1">
                {withShare.map((c) => (
                  <li
                    key={c.slot}
                    className="flex min-h-[44px] items-center justify-between gap-2 rounded-[10px] bg-surface-2 px-3"
                  >
                    <span className="min-w-0 truncate text-sm text-foreground">
                      <span className="text-muted-foreground">Slot {c.slot} · </span>
                      {c.name || 'Unnamed channel'}
                    </span>
                    <Button
                      variant="ghost"
                      className="min-h-[44px] shrink-0 font-normal"
                      aria-label={`Copy link for ${c.name || `slot ${c.slot}`}`}
                      onClick={() =>
                        void copy(c.share as string, `${c.name || `Slot ${c.slot}`} link`)
                      }
                    >
                      <Copy className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  </li>
                ))}
              </ul>
            ) : (
              <Hint>No channel links to show.</Hint>
            )}
            <div className="flex flex-wrap gap-2">
              <Button
                variant="secondary"
                className="min-h-[44px] font-normal"
                onClick={() => download(withKeys, true)}
              >
                <Download className="mr-2 h-4 w-4" aria-hidden="true" />
                Download with channel keys
              </Button>
              <Button variant="ghost" className="min-h-[44px] font-normal" onClick={hideLinks}>
                Hide
              </Button>
            </div>
          </>
        ) : (
          <>
            <Hint>Channel links and a backup with the channel keys, after you confirm.</Hint>
            <Button
              variant="secondary"
              className="min-h-[44px] font-normal"
              disabled={linksBusy}
              onClick={() => void showLinks()}
            >
              <Eye className="mr-2 h-4 w-4" aria-hidden="true" />
              {linksBusy ? 'Reading...' : 'Show channel keys'}
            </Button>
          </>
        )}
        {linksMsg && <Hint>{linksMsg}</Hint>}
      </div>

      <div className="space-y-2">
        <p className="text-sm text-foreground">Private key</p>
        {key ? (
          <div className="space-y-2" data-testid="othex-private-key">
            <p className="break-all font-mono text-xs text-foreground select-text">{key}</p>
            <Hint>Hides in {left} s.</Hint>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="secondary"
                className="min-h-[44px] font-normal"
                onClick={() => void copy(key, 'Private key')}
              >
                <Copy className="mr-2 h-4 w-4" aria-hidden="true" />
                Copy
              </Button>
              <Button variant="ghost" className="min-h-[44px] font-normal" onClick={hideKey}>
                Hide now
              </Button>
            </div>
          </div>
        ) : (
          <>
            <Hint>
              To move this identity to another radio. Shown for 30 seconds after you confirm.
            </Hint>
            <Button
              variant="secondary"
              className="min-h-[44px] font-normal"
              disabled={keyBusy}
              onClick={() => void reveal()}
            >
              <Eye className="mr-2 h-4 w-4" aria-hidden="true" />
              {keyBusy ? 'Reading...' : 'Show private key'}
            </Button>
          </>
        )}
        {keyMsg && <Hint>{keyMsg}</Hint>}
      </div>
    </div>
  );
}
