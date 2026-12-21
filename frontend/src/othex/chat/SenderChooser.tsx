// Othex: several contacts share a sender's name. Before opening a direct chat,
// show who is who (short key, last heard, route) and let the user pick.

import { ContactAvatar } from '../../components/ContactAvatar';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog';
import type { Contact } from '../../types';
import { shortKey, timeAgo } from '../format';

export function lastHeardAt(c: Contact): number {
  return Math.max(c.last_seen ?? 0, c.last_advert ?? 0);
}

export function routeLabel(c: Contact): string {
  const hops = c.direct_path_len;
  if (hops == null || hops < 0) return 'No known route';
  if (hops === 0) return 'Direct';
  return hops === 1 ? '1 hop' : `${hops} hops`;
}

export function SenderChooser({
  name,
  choices,
  open,
  onOpenChange,
  onPick,
}: {
  name: string;
  choices: Contact[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onPick: (contact: Contact) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" onClick={(e) => e.stopPropagation()}>
        <DialogHeader>
          <DialogTitle className="font-medium">Which {name}?</DialogTitle>
          <DialogDescription>
            {choices.length} contacts use this name. Pick the one to message.
          </DialogDescription>
        </DialogHeader>
        <ul className="flex flex-col gap-1" data-testid="sender-chooser">
          {choices.map((c, i) => (
            <li key={c.public_key}>
              <button
                type="button"
                onClick={() => {
                  onOpenChange(false);
                  onPick(c);
                }}
                className="flex min-h-[56px] w-full items-center gap-3 rounded-md px-3 py-2 text-left hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <ContactAvatar
                  name={c.name}
                  publicKey={c.public_key}
                  size={32}
                  contactType={c.type}
                />
                <span className="flex min-w-0 flex-col">
                  <span className="truncate text-[0.9375rem] text-foreground">
                    {c.name ?? name}
                    {i === 0 && choices.length > 1 && (
                      <span className="ml-2 text-[0.8125rem] text-muted-foreground">
                        heard most recently
                      </span>
                    )}
                  </span>
                  <span className="text-[0.8125rem] text-muted-foreground">
                    Key {shortKey(c.public_key)} · heard {timeAgo(lastHeardAt(c) || null)} ·{' '}
                    {routeLabel(c)}
                  </span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}
