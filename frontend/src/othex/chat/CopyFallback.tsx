// Othex: when the browser refuses to copy (plain http, no permission), show the
// text selected in a small sheet so it can be copied by hand, never a silent fail.

import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog';
import { copyText } from './clipboard';

export function CopyFallbackDialog({
  text,
  onClose,
}: {
  text: string | null;
  onClose: () => void;
}) {
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    if (text === null) return;
    const t = window.setTimeout(() => areaRef.current?.select(), 50);
    return () => window.clearTimeout(t);
  }, [text]);
  return (
    <Dialog open={text !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md" onClick={(e) => e.stopPropagation()}>
        <DialogHeader>
          <DialogTitle className="font-medium">Copy by hand</DialogTitle>
          <DialogDescription>
            This browser did not allow copying. The text is selected below: press and hold (or
            Ctrl+C) to copy it.
          </DialogDescription>
        </DialogHeader>
        <textarea
          ref={areaRef}
          readOnly
          value={text ?? ''}
          aria-label="Text to copy"
          data-testid="copy-fallback"
          rows={Math.min(8, Math.max(2, (text ?? '').split('\n').length + 1))}
          className="w-full select-text resize-none rounded-othex bg-surface-2 p-3 font-mono text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onFocus={(e) => e.currentTarget.select()}
        />
      </DialogContent>
    </Dialog>
  );
}

/**
 * Copy with a visible fallback. `copy` resolves true when the clipboard took it;
 * otherwise the fallback sheet opens. Render `fallback` once in the component.
 */
export function useCopyWithFallback(): {
  copy: (text: string) => Promise<boolean>;
  fallback: ReactNode;
} {
  const [shown, setShown] = useState<string | null>(null);
  const copy = useCallback(async (text: string) => {
    const ok = await copyText(text);
    if (!ok) setShown(text);
    return ok;
  }, []);
  return { copy, fallback: <CopyFallbackDialog text={shown} onClose={() => setShown(null)} /> };
}
