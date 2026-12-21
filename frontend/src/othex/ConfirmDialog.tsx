import { useCallback, useRef, useState, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../components/ui/dialog';
import { Button } from '../components/ui/button';

export interface ConfirmRequest {
  title: string;
  /** Plain words: what will be sent to the radio. */
  sends: ReactNode;
  /** Optional detail, e.g. the exact command text. */
  detail?: string;
  confirmLabel?: string;
}

/** Shown when the user says no; upstream forms show it as their error line. */
export const NOT_SENT_MESSAGE = 'Cancelled. Nothing was sent to the radio.';

function ConfirmDialogView({
  request,
  onFinish,
}: {
  request: ConfirmRequest | null;
  onFinish: (ok: boolean) => void;
}) {
  return (
    <Dialog open={request !== null} onOpenChange={(open) => !open && onFinish(false)}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle className="font-normal">{request?.title}</DialogTitle>
          <DialogDescription asChild>
            <div className="space-y-2">
              <p>{request?.sends}</p>
              {request?.detail && (
                <pre className="whitespace-pre-wrap break-all rounded-md bg-muted p-3 text-xs text-foreground">
                  {request.detail}
                </pre>
              )}
            </div>
          </DialogDescription>
        </DialogHeader>
        <DialogFooter className="gap-2">
          <Button variant="secondary" className="min-h-[44px]" onClick={() => onFinish(false)}>
            Cancel
          </Button>
          <Button className="min-h-[44px] font-normal" onClick={() => onFinish(true)}>
            {request?.confirmLabel ?? 'Send'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Othex: every radio action asks first, saying exactly what will be sent.
 * `confirm()` resolves true when the user agrees.
 */
export function useConfirm(): {
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  dialog: ReactNode;
} {
  const [request, setRequest] = useState<ConfirmRequest | null>(null);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  const finish = useCallback((ok: boolean) => {
    resolver.current?.(ok);
    resolver.current = null;
    setRequest(null);
  }, []);

  const confirm = useCallback((req: ConfirmRequest) => {
    resolver.current?.(false);
    setRequest(req);
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
    });
  }, []);

  const dialog = <ConfirmDialogView request={request} onFinish={finish} />;

  return { confirm, dialog };
}

// Same dialog for callers that cannot render one (hooks, upstream handlers).
let host: { el: HTMLElement; root: Root } | null = null;
let pending: ((ok: boolean) => void) | null = null;

function renderHost(request: ConfirmRequest | null): void {
  if (!host || !host.el.isConnected) {
    const el = document.createElement('div');
    el.setAttribute('data-othex-confirm-host', '');
    document.body.appendChild(el);
    host = { el, root: createRoot(el) };
  }
  host.root.render(<ConfirmDialogView request={request} onFinish={finishHost} />);
}

function finishHost(ok: boolean): void {
  const resolve = pending;
  pending = null;
  renderHost(null);
  resolve?.(ok);
}

/**
 * Othex: ask before a radio action from code that has no dialog of its own.
 * Resolves false on Cancel, on close, or when a newer request replaces this one.
 */
export function confirmRadioAction(req: ConfirmRequest): Promise<boolean> {
  if (typeof document === 'undefined') return Promise.resolve(false);
  pending?.(false);
  return new Promise<boolean>((resolve) => {
    pending = resolve;
    renderHost(req);
  });
}
