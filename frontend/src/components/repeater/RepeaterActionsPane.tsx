import { Button } from '../ui/button';
import { RepeaterPane } from './repeaterPaneShared';

const IDLE = { loading: false, attempt: 0, error: null, fetched_at: null };

/** Othex: every action asks first through the shared confirm (no double tap). */
export function ActionsPane({
  onSendZeroHopAdvert,
  onSendFloodAdvert,
  onSyncClock,
  onReboot,
  consoleLoading,
}: {
  onSendZeroHopAdvert: () => void;
  onSendFloodAdvert: () => void;
  onSyncClock: () => void;
  onReboot: () => void;
  consoleLoading: boolean;
}) {
  const btn = 'min-h-[44px] font-normal';
  return (
    <RepeaterPane title="Actions" state={IDLE}>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="secondary"
          className={btn}
          onClick={onSendZeroHopAdvert}
          disabled={consoleLoading}
        >
          Zero Hop Advert
        </Button>
        <Button
          variant="secondary"
          className={btn}
          onClick={onSendFloodAdvert}
          disabled={consoleLoading}
        >
          Flood Advert
        </Button>
        <Button variant="secondary" className={btn} onClick={onSyncClock} disabled={consoleLoading}>
          Sync Clock
        </Button>
        <Button variant="secondary" className={btn} onClick={onReboot} disabled={consoleLoading}>
          Reboot
        </Button>
      </div>
    </RepeaterPane>
  );
}
