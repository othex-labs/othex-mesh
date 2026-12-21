import { useState, type MouseEvent } from 'react';
import { Check, Copy } from 'lucide-react';

import { cn } from '@/lib/utils';
import { copyText } from './chat/clipboard';
import { CopyFallbackDialog } from './chat/CopyFallback';

export { copyText };

/** Small copy button for a message. 44px hit area, compact look. */
export function CopyMessageButton({
  text,
  label = 'Copy message',
  className,
}: {
  text: string;
  label?: string;
  className?: string;
}) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const [manual, setManual] = useState<string | null>(null);
  const onClick = async (e: MouseEvent) => {
    e.stopPropagation();
    const ok = await copyText(text);
    setState(ok ? 'copied' : 'failed');
    if (!ok) setManual(text); // show it selected to copy by hand
    window.setTimeout(() => setState('idle'), 1500);
  };
  return (
    <>
      <button
        type="button"
        onClick={onClick}
        title={state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : label}
        aria-label={state === 'copied' ? 'Copied' : label}
        className={cn(
          'othex-copy inline-flex h-11 w-11 -my-3 -mr-3 items-center justify-center align-middle rounded-md',
          'text-muted-foreground opacity-60 hover:opacity-100 focus-visible:opacity-100',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          className
        )}
      >
        {state === 'copied' ? (
          <Check className="h-3.5 w-3.5" aria-hidden="true" />
        ) : (
          <Copy className="h-3.5 w-3.5" aria-hidden="true" />
        )}
      </button>
      <CopyFallbackDialog text={manual} onClose={() => setManual(null)} />
    </>
  );
}
