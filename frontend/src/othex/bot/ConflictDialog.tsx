import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';

import type { ConflictField } from './api';
import { pathLabel, valueText } from './state';

/**
 * Othex bot: a save made on top of older settings clashed with a change made
 * elsewhere. Shows both values per field; the user keeps theirs or takes the
 * saved ones. Nothing was saved yet.
 */
export function ConflictDialog({
  conflicts,
  onKeepMine,
  onUseSaved,
  busy,
  channelName,
}: {
  conflicts: ConflictField[] | null;
  /** Name for a channel key; the key itself is never shown. */
  channelName?: (key: string) => string | null;
  onKeepMine: () => void;
  onUseSaved: () => void;
  busy?: boolean;
}) {
  return (
    <Dialog open={conflicts !== null} onOpenChange={(o) => !o && onUseSaved()}>
      <DialogContent className="max-h-[90dvh] max-w-md overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="font-normal">Changed somewhere else</DialogTitle>
          <DialogDescription>
            Someone saved these settings after you opened the page. Nothing of yours was saved yet.
            Pick which to keep.
          </DialogDescription>
        </DialogHeader>
        <ul className="flex flex-col gap-3" data-testid="bot-conflicts">
          {(conflicts ?? []).map((c) => (
            <li key={c.path} className="rounded-[10px] bg-muted px-3 py-2">
              <p className="text-sm text-foreground">{pathLabel(c.path, channelName)}</p>
              <div className="mt-1 grid grid-cols-2 gap-3 text-xs">
                <div>
                  <p className="text-muted-foreground">Yours</p>
                  <p className="break-words text-foreground">{valueText(c.mine)}</p>
                </div>
                <div>
                  <p className="text-muted-foreground">Saved now</p>
                  <p className="break-words text-foreground">{valueText(c.theirs)}</p>
                </div>
              </div>
            </li>
          ))}
        </ul>
        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal"
            disabled={busy}
            onClick={onUseSaved}
          >
            Use saved
          </Button>
          <Button
            type="button"
            className="min-h-[44px] font-normal"
            disabled={busy}
            onClick={onKeepMine}
          >
            Keep mine
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
