// Othex: images in the composer. Paste (Ctrl+V or long-press Paste), drop, or
// the image button opens the send-an-image sheet; after the upload the short
// link goes in at the caret. The message is never sent by this, and the draft
// is never cleared.

import {
  useCallback,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type DragEvent,
  type ReactNode,
  type RefObject,
} from 'react';
import { ImagePlus } from 'lucide-react';

import { toast } from '../../components/ui/sonner';
import { cn } from '../../lib/utils';
import type { TextWithCaret } from '../mentions';
import type { UploadResult } from './api';
import { MeshpicSheet } from './MeshpicSheet';
import { firstImageFile } from './prepareImage';

const encoder = new TextEncoder();
const byteLen = (s: string) => encoder.encode(s).length;

export const ACCEPT = 'image/jpeg,image/png,image/gif,image/webp';

/** Put `link` into `text` at [start, end), with a space on each side where needed. */
export function insertLink(text: string, start: number, end: number, link: string): TextWithCaret {
  const s = Math.max(0, Math.min(start, text.length));
  const e = Math.max(s, Math.min(end, text.length));
  const before = text.slice(0, s);
  const after = text.slice(e);
  const lead = before.length > 0 && !/\s$/.test(before) ? ' ' : '';
  const trail = after.length === 0 || !/^\s/.test(after) ? ' ' : '';
  const inserted = `${lead}${link}${trail}`;
  return { text: before + inserted + after, caret: before.length + inserted.length };
}

function hasPlainText(data: DataTransfer | null): boolean {
  if (!data) return false;
  try {
    return data.getData('text/plain').trim().length > 0;
  } catch {
    return false;
  }
}

export interface MeshpicComposer {
  textareaProps: {
    onPaste: (e: ClipboardEvent<HTMLTextAreaElement>) => void;
    onDragOver: (e: DragEvent<HTMLTextAreaElement>) => void;
    onDrop: (e: DragEvent<HTMLTextAreaElement>) => void;
  };
  button: ReactNode;
  sheet: ReactNode;
}

export function useMeshpicComposer({
  textareaRef,
  commit,
  disabled,
  hardLimit,
  initialFile = null,
  onFileChange,
}: {
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  commit: (next: (prev: string) => TextWithCaret) => void;
  disabled: boolean;
  /** Byte limit of a message here (null: no limit). */
  hardLimit: number | null;
  /** Image still waiting from this conversation's draft (reopens the sheet). */
  initialFile?: File | null;
  /** Told whenever the waiting image changes, so the draft can keep it. */
  onFileChange?: (file: File | null) => void;
}): MeshpicComposer {
  const [file, setFileState] = useState<File | null>(initialFile);
  const onFileChangeRef = useRef(onFileChange);
  onFileChangeRef.current = onFileChange;
  const setFile = useCallback((next: File | null) => {
    setFileState(next);
    onFileChangeRef.current?.(next);
  }, []);
  const selection = useRef<{ start: number; end: number } | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const open = useCallback(
    (picked: File) => {
      if (disabled) return;
      const el = textareaRef.current;
      selection.current = el
        ? { start: el.selectionStart ?? el.value.length, end: el.selectionEnd ?? el.value.length }
        : null;
      setFile(picked);
    },
    [disabled, textareaRef, setFile]
  );

  const onPaste = useCallback(
    (e: ClipboardEvent<HTMLTextAreaElement>) => {
      // Copied text (even with a picture beside it, as from a document) pastes as text.
      if (hasPlainText(e.clipboardData)) return;
      const picked = firstImageFile(e.clipboardData);
      if (!picked) return;
      e.preventDefault();
      open(picked);
    },
    [open]
  );

  const onDragOver = useCallback((e: DragEvent<HTMLTextAreaElement>) => {
    if (Array.from(e.dataTransfer?.types ?? []).includes('Files')) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    }
  }, []);

  const onDrop = useCallback(
    (e: DragEvent<HTMLTextAreaElement>) => {
      const files = Array.from(e.dataTransfer?.files ?? []);
      if (files.length === 0) return;
      e.preventDefault();
      const picked = firstImageFile(e.dataTransfer);
      if (!picked) {
        toast.error('Not an image that can be sent', {
          description: 'Only JPG, PNG, GIF and WebP images can be sent.',
        });
        return;
      }
      if (files.length > 1) toast.message('One image at a time. The first one is open.');
      open(picked);
    },
    [open]
  );

  const onPicked = (e: ChangeEvent<HTMLInputElement>) => {
    const picked = e.target.files?.[0];
    e.target.value = ''; // the same file can be picked again
    if (picked) open(picked);
  };

  const close = useCallback(() => {
    setFile(null);
    window.setTimeout(() => textareaRef.current?.focus(), 0);
  }, [textareaRef, setFile]);

  const onUploaded = useCallback(
    (result: UploadResult) => {
      const sel = selection.current;
      commit((prev) =>
        insertLink(prev, sel?.start ?? prev.length, sel?.end ?? prev.length, result.link)
      );
      setFile(null);
      window.setTimeout(() => {
        const el = textareaRef.current;
        el?.focus();
        const bytes = byteLen(el?.value ?? result.link);
        if (hardLimit !== null && bytes > hardLimit) {
          toast.warning('Link added, but the message is too long', {
            description: `${bytes} of ${hardLimit} bytes. Shorten the text before you send.`,
          });
        } else {
          toast.success('Link added. Press Send when ready.');
        }
      }, 0);
    },
    [commit, hardLimit, textareaRef, setFile]
  );

  const button = (
    <>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        className="hidden"
        tabIndex={-1}
        aria-hidden="true"
        data-testid="meshpic-file-input"
        onChange={onPicked}
      />
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        disabled={disabled}
        aria-label="Add an image"
        title="Add an image (uploads to meshpic.org)"
        className={cn(
          'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md',
          'text-muted-foreground hover:bg-muted/40 hover:text-foreground',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          'disabled:cursor-not-allowed disabled:opacity-50'
        )}
      >
        <ImagePlus className="h-5 w-5" aria-hidden="true" />
      </button>
    </>
  );

  const sheet = <MeshpicSheet file={file} onClose={close} onUploaded={onUploaded} />;

  return { textareaProps: { onPaste, onDragOver, onDrop }, button, sheet };
}
