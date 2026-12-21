import { Banner } from './ui';
import { useCapabilities, useServerReachable } from './capabilities';

export const SERVER_UNREACHABLE_TEXT = 'Server not reachable. Trying again…';
export const READ_ONLY_TEXT = 'Listen only: the radio is connected read-only. Sending is off.';

/** Othex: calm notice shown while the server has the radio in listen-only mode. */
export function ReadOnlyBanner() {
  const { readOnly } = useCapabilities();
  if (!readOnly) return null;
  return <Banner tone="off">{READ_ONLY_TEXT}</Banner>;
}

/** Othex: shown while the live link to the server is down (after a short grace). */
export function ServerUnreachableBanner() {
  const reachable = useServerReachable();
  if (reachable) return null;
  return <Banner tone="warn">{SERVER_UNREACHABLE_TEXT}</Banner>;
}

/** Othex: queued messages stayed on the radio; stays until the server clears it. */
export function QueueHeldBanner() {
  const { queueHeld } = useCapabilities();
  if (!queueHeld) return null;
  return (
    <Banner tone="warn">
      Queued messages are still on the radio. {queueHeld.replace(/\.+$/, '')}. They are read after
      the next connect.
    </Banner>
  );
}

/** Othex: every shell-level notice, in priority order. */
export function ShellBanners() {
  return (
    <>
      <ServerUnreachableBanner />
      <ReadOnlyBanner />
      <QueueHeldBanner />
    </>
  );
}

export default ReadOnlyBanner;
