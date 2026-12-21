// Othex: the "send an image" sheet. Shows the cleaned image, asks how long
// meshpic keeps it, says plainly who can see it, then uploads on request.

import { useEffect, useRef, useState } from 'react';

import { Button } from '../../components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog';
import { toast } from '../../components/ui/sonner';
import { cn } from '../../lib/utils';
import {
  DEFAULT_RETENTION_HOURS,
  MeshpicApiError,
  RETENTION_CHOICES,
  retentionLabel,
  uploadImage,
  type MeshpicErrorKind,
  type UploadResult,
} from './api';
import { MyUploads } from './MyUploads';
import { formatBytes, prepareImage, PrepareError, type PreparedImage } from './prepareImage';

const NOTE = 'text-xs leading-snug text-muted-foreground';

const ERROR_TITLES: Record<MeshpicErrorKind | PrepareError['kind'], string> = {
  'too-big': 'Image too big',
  type: 'Not an image that can be sent',
  unreadable: 'Image could not be read',
  rate: 'Too many uploads',
  offline: 'Offline',
  down: 'meshpic.org is not answering',
  other: 'Upload did not work',
};

/** The message without a leading repeat of the title ("X. Try again" -> "Try again"). */
export function afterTitle(title: string, message: string): string {
  if (!message.toLowerCase().startsWith(title.toLowerCase())) return message;
  return message.slice(title.length).replace(/^[\s.:,;-]+/, '');
}

/** One line for the sheet: the title, then whatever the message adds. */
export function errorLine(title: string, message: string): string {
  const rest = afterTitle(title, message);
  if (!rest) return `${title}.`;
  return rest === message ? `${title}: ${message}` : `${title}. ${rest}`;
}

export function privacyLine(hours: number): string {
  return `Uploads to meshpic.org. Anyone with the link can see it. Deleted after ${retentionLabel(hours)}.`;
}

const PREPARING = { step: 'preparing' } as const;

type State =
  | { step: 'preparing' }
  | { step: 'ready'; image: PreparedImage; url: string }
  | { step: 'uploading'; image: PreparedImage; url: string }
  | { step: 'failed'; title: string; message: string; image?: PreparedImage; url?: string };

export function MeshpicSheet({
  file,
  onClose,
  onUploaded,
  prepare = prepareImage,
}: {
  /** The picked, pasted or dropped file; null keeps the sheet closed. */
  file: File | null;
  onClose: () => void;
  onUploaded: (result: UploadResult) => void;
  prepare?: (file: Blob) => Promise<PreparedImage>;
}) {
  // The state is tied to the file it was made for. After a close (or a new pick)
  // the old preview URL is revoked, so a state for another file is never shown.
  const [held, setHeld] = useState<{ file: File | null; state: State }>({
    file: null,
    state: PREPARING,
  });
  const state: State = file !== null && held.file === file ? held.state : PREPARING;
  const setState = (next: State) => setHeld({ file, state: next });
  const [hours, setHours] = useState(DEFAULT_RETENTION_HOURS);
  const [showUploads, setShowUploads] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!file) return;
    let cancelled = false;
    let url: string | null = null;
    setHeld({ file, state: PREPARING });
    setHours(DEFAULT_RETENTION_HOURS);
    prepare(file)
      .then((image) => {
        if (cancelled) return;
        url = URL.createObjectURL(image.blob);
        setHeld({ file, state: { step: 'ready', image, url } });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const kind = err instanceof PrepareError ? err.kind : 'unreadable';
        const message = err instanceof Error ? err.message : 'This image could not be read.';
        setHeld({ file, state: { step: 'failed', title: ERROR_TITLES[kind], message } });
        toast.error(ERROR_TITLES[kind], { description: afterTitle(ERROR_TITLES[kind], message) });
      });
    return () => {
      cancelled = true;
      abortRef.current?.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [file, prepare]);

  const image =
    state.step === 'ready' || state.step === 'uploading'
      ? state.image
      : state.step === 'failed'
        ? state.image
        : undefined;
  const url =
    state.step === 'ready' || state.step === 'uploading'
      ? state.url
      : state.step === 'failed'
        ? state.url
        : undefined;

  const upload = async () => {
    if (!image || !url || state.step === 'uploading') return;
    const ctl = new AbortController();
    abortRef.current = ctl;
    setState({ step: 'uploading', image, url });
    try {
      const result = await uploadImage(image.blob, hours, ctl.signal);
      if (!result.retention_applied) {
        toast.warning('Uploaded, but the keep time could not be set', {
          description: 'meshpic.org keeps it 1 day. You can delete it any time under My uploads.',
        });
      }
      onUploaded(result);
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      const kind = err instanceof MeshpicApiError ? err.kind : 'other';
      const message = err instanceof Error ? err.message : 'The upload did not work.';
      setState({ step: 'failed', title: ERROR_TITLES[kind], message, image, url });
      const rest = afterTitle(ERROR_TITLES[kind], message);
      toast.error(ERROR_TITLES[kind], {
        description: rest ? `${rest} Your message was kept.` : 'Your message was kept.',
      });
    } finally {
      abortRef.current = null;
    }
  };

  const cancel = () => {
    if (abortRef.current) {
      abortRef.current.abort();
      toast.info('Upload stopped', {
        description:
          'If it had already reached meshpic.org, it is listed under My uploads, where you can delete it.',
      });
    }
    onClose();
  };

  const busy = state.step === 'uploading' || state.step === 'preparing';

  return (
    <Dialog open={file !== null} onOpenChange={(open) => !open && cancel()}>
      <DialogContent className="max-h-[92dvh] max-w-md overflow-y-auto p-4 sm:p-6">
        <DialogHeader>
          <DialogTitle className="font-normal">Send an image</DialogTitle>
          <DialogDescription className={NOTE}>
            The message gets a short link to the image, not the image itself.
          </DialogDescription>
        </DialogHeader>

        <div className="flex min-h-[120px] items-center justify-center rounded-othex bg-surface-2 p-2">
          {url ? (
            <img
              src={url}
              alt="The image to upload"
              className="max-h-48 max-w-full rounded object-contain"
            />
          ) : file && state.step === 'preparing' ? (
            <p className={NOTE} role="status">
              Getting the image ready...
            </p>
          ) : null}
        </div>
        {image && (
          <p className={NOTE}>
            {image.animated
              ? `Animated GIF, ${formatBytes(image.blob.size)}. Hidden notes in the file removed.`
              : `${image.width} x ${image.height}, ${formatBytes(image.blob.size)}. Location and camera details removed.`}
          </p>
        )}

        {state.step === 'failed' && (
          <p className="text-sm leading-snug text-warning" role="alert">
            {errorLine(state.title, state.message)}
          </p>
        )}

        <fieldset className="space-y-1" disabled={!image || state.step === 'uploading'}>
          <legend className={cn(NOTE, 'pb-1')}>Keep it on meshpic.org for</legend>
          <div className="flex flex-wrap gap-1">
            {RETENTION_CHOICES.map((c) => (
              <label
                key={c.hours}
                className={cn(
                  'inline-flex min-h-[44px] min-w-[44px] cursor-pointer items-center justify-center rounded-othex px-3 text-sm',
                  'focus-within:ring-2 focus-within:ring-ring',
                  hours === c.hours
                    ? 'bg-[hsl(var(--othex-button))] text-[hsl(var(--othex-button-foreground))]'
                    : 'bg-surface-2 text-muted-foreground hover:bg-surface-3'
                )}
              >
                <input
                  type="radio"
                  name="othex-meshpic-retention"
                  className="sr-only"
                  checked={hours === c.hours}
                  onChange={() => setHours(c.hours)}
                />
                {c.short}
              </label>
            ))}
          </div>
        </fieldset>

        <p className="text-sm leading-snug text-foreground" data-testid="meshpic-privacy">
          {privacyLine(hours)}
        </p>

        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal"
            onClick={cancel}
          >
            Cancel
          </Button>
          <Button
            type="button"
            className="min-h-[44px] bg-[hsl(var(--othex-button))] font-normal text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]"
            disabled={!image || busy}
            onClick={() => void upload()}
          >
            {state.step === 'uploading'
              ? 'Uploading...'
              : state.step === 'failed' && image
                ? 'Try again'
                : 'Upload'}
          </Button>
        </DialogFooter>

        <div>
          <button
            type="button"
            className="min-h-[44px] text-sm text-muted-foreground underline-offset-4 hover:underline"
            aria-expanded={showUploads}
            onClick={() => setShowUploads((v) => !v)}
          >
            {showUploads ? 'Hide my uploads' : 'My uploads'}
          </button>
          {showUploads && <MyUploads className="pt-1" />}
        </div>
      </DialogContent>
    </Dialog>
  );
}
