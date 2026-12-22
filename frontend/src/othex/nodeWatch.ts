// Othex 1.2.0: the watch list (favorites) tells open pages when a node goes
// quiet or is heard again. The server sends "othex_node_watch"; this shows it
// as a toast that opens the node's page.

import { toast } from '../components/ui/sonner';

export const NODE_WATCH_EVENT = 'othex_node_watch';

export interface NodeWatchEvent {
  public_key: string;
  name: string | null;
  state: 'quiet' | 'back';
  silent_for_s?: number | null;
  quiet_for_s?: number | null;
}

export function span(seconds: number | null | undefined): string {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  if (s >= 2 * 86400) return `${Math.floor(s / 86400)} days`;
  if (s >= 2 * 3600) return `${Math.floor(s / 3600)} h`;
  return `${Math.max(1, Math.floor(s / 60))} min`;
}

/** Show one watch change; anything malformed is ignored. */
export function showNodeWatchToast(data: unknown): void {
  const ev = data as Partial<NodeWatchEvent> | null;
  const key = typeof ev?.public_key === 'string' ? ev.public_key.toLowerCase() : '';
  if (!/^[0-9a-f]{64}$/.test(key) || (ev?.state !== 'quiet' && ev?.state !== 'back')) return;
  const name = typeof ev.name === 'string' && ev.name ? ev.name : `Node ${key.slice(0, 8)}`;
  const quiet = ev.state === 'quiet';
  toast(quiet ? `${name} went quiet` : `${name} is back`, {
    id: `othex-node-${key.slice(0, 8)}`,
    description: quiet
      ? `Not heard for ${span(ev.silent_for_s)}.`
      : `Heard again; it had gone quiet ${span(ev.quiet_for_s)} ago.`,
    action: {
      label: 'Open',
      onClick: () => {
        window.location.hash = `#othex/node/${key}`;
      },
    },
  });
}
