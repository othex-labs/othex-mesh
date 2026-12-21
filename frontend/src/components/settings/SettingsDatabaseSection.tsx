import { useState, useEffect, useRef } from 'react';
import { Input } from '../ui/input';
import { Label } from '../ui/label';
import { Button } from '../ui/button';
import { toast } from '../ui/sonner';
import { api } from '../../api';
import { formatTime } from '../../utils/messageParser';
import type { AppSettings, AppSettingsUpdate, HealthStatus } from '../../types';
import { useConfirm } from '../../othex/ConfirmDialog'; // Othex
import {
  describeSpan,
  fetchCleanupPreview,
  type CleanupPreview,
} from '../../othex/settings/dbmaint'; // Othex

export function SettingsDatabaseSection({
  appSettings,
  health,
  onSaveAppSettings,
  onHealthRefresh,
  className,
}: {
  appSettings: AppSettings;
  health: HealthStatus | null;
  onSaveAppSettings: (update: AppSettingsUpdate) => Promise<void>;
  onHealthRefresh: () => Promise<void>;
  className?: string;
}) {
  const [retentionDays, setRetentionDays] = useState('14');
  // Othex: one cleanup at a time; both buttons wait while either runs
  const [running, setRunning] = useState<null | 'delete' | 'purge'>(null);
  const runningRef = useRef(false);
  const cleaning = running === 'delete';
  const purgingDecryptedRaw = running === 'purge';
  const { confirm, dialog: confirmDialog } = useConfirm();
  const [autoDecryptOnAdvert, setAutoDecryptOnAdvert] = useState(false);

  const saveChainRef = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => {
    setAutoDecryptOnAdvert(appSettings.auto_decrypt_dm_on_advert);
  }, [appSettings]);

  const handleCleanup = async () => {
    const days = parseInt(retentionDays, 10);
    if (isNaN(days) || days < 1) {
      toast.error('Invalid retention days', {
        description: 'Retention days must be at least 1',
      });
      return;
    }

    if (runningRef.current) return;
    runningRef.current = true;
    setRunning('delete');

    try {
      // Othex: show what goes before anything is deleted
      const preview = await previewOrNull(days);
      if (preview && preview.undecrypted.count === 0) {
        toast.success('Nothing to delete', {
          description: `No undecrypted packets are older than ${days} day${days === 1 ? '' : 's'}.`,
        });
        return;
      }
      const ok = await confirm({
        title: 'Delete undecrypted packets?',
        sends: preview
          ? `${describeSpan(preview.undecrypted)} will be deleted for good. They can never be decrypted later.`
          : `Undecrypted packets older than ${days} days will be deleted for good. They can never be decrypted later.`,
        confirmLabel: 'Delete',
      });
      if (!ok) return;
      const result = await api.runMaintenance({ pruneUndecryptedDays: days });
      toast.success('Database cleanup complete', {
        description: `Deleted ${result.packets_deleted} old packet${result.packets_deleted === 1 ? '' : 's'}`,
      });
      await onHealthRefresh();
    } catch (err) {
      console.error('Failed to run maintenance:', err);
      toast.error('Database cleanup failed', {
        description: err instanceof Error ? err.message : 'Unknown error',
      });
    } finally {
      runningRef.current = false;
      setRunning(null);
    }
  };

  const handlePurgeDecryptedRawPackets = async () => {
    if (runningRef.current) return;
    runningRef.current = true;
    setRunning('purge');

    try {
      const preview = await previewOrNull(parseInt(retentionDays, 10) || 14);
      if (preview && preview.linked.count === 0) {
        toast.success('Nothing to purge', {
          description: 'No decrypted messages have raw packets stored.',
        });
        return;
      }
      const ok = await confirm({
        title: 'Purge archival raw packets?',
        sends: preview
          ? `${describeSpan(preview.linked)} behind decrypted messages will be deleted. The messages stay in chat.`
          : 'Raw packets behind decrypted messages will be deleted. The messages stay in chat.',
        confirmLabel: 'Purge',
      });
      if (!ok) return;
      const result = await api.runMaintenance({ purgeLinkedRawPackets: true });
      toast.success('Decrypted raw packets purged', {
        description: `Deleted ${result.packets_deleted} raw packet${result.packets_deleted === 1 ? '' : 's'}`,
      });
      await onHealthRefresh();
    } catch (err) {
      console.error('Failed to purge decrypted raw packets:', err);
      toast.error('Failed to purge decrypted raw packets', {
        description: err instanceof Error ? err.message : 'Unknown error',
      });
    } finally {
      runningRef.current = false;
      setRunning(null);
    }
  };

  const previewOrNull = async (days: number): Promise<CleanupPreview | null> => {
    try {
      return await fetchCleanupPreview(days);
    } catch {
      return null; // still ask, just without the numbers
    }
  };

  const persistAppSettings = (update: AppSettingsUpdate, revert: () => void): Promise<void> => {
    const chained = saveChainRef.current.then(async () => {
      try {
        await onSaveAppSettings(update);
      } catch (err) {
        console.error('Failed to save database settings:', err);
        revert();
        toast.error('Failed to save setting', {
          description: err instanceof Error ? err.message : 'Unknown error',
        });
      }
    });
    saveChainRef.current = chained;
    return chained;
  };

  return (
    <div className={className}>
      {/* ── Database Overview ── */}
      <div className="space-y-3">
        <h3 className="text-base font-medium">Database Overview</h3>
        <div className="rounded-[12px] bg-card p-3 space-y-2">
          <div className="flex justify-between items-center">
            <span className="text-sm">Database size</span>
            <span className="text-sm font-medium">{health?.database_size_mb ?? '?'} MB</span>
          </div>
          <div className="flex justify-between items-center">
            <span className="text-sm">Oldest undecrypted packet</span>
            {health?.oldest_undecrypted_timestamp ? (
              <span className="text-sm font-medium">
                {formatTime(health.oldest_undecrypted_timestamp)}
                <span className="font-normal text-muted-foreground ml-1">
                  ({Math.floor((Date.now() / 1000 - health.oldest_undecrypted_timestamp) / 86400)}{' '}
                  days)
                </span>
              </span>
            ) : (
              <span className="text-sm text-muted-foreground">None</span>
            )}
          </div>
        </div>
      </div>

      {/* ── Storage Cleanup ── */}
      <div className="space-y-4">
        <h3 className="text-base font-medium">Storage Cleanup</h3>

        <div className="rounded-[12px] bg-card p-3 space-y-2">
          <h3 className="text-sm font-medium">Delete Undecrypted Packets</h3>
          <p className="text-[0.8125rem] text-muted-foreground">
            Permanently deletes stored raw packets that have not yet been decrypted. These are
            retained in case you later obtain the correct key — once deleted, these messages can
            never be recovered.
          </p>
          <div className="flex gap-2 items-end">
            <div className="space-y-1">
              <Label htmlFor="retention-days" className="text-xs text-muted-foreground">
                Older than (days)
              </Label>
              <Input
                id="retention-days"
                type="number"
                min="1"
                max="365"
                value={retentionDays}
                onChange={(e) => setRetentionDays(e.target.value)}
                className="w-24"
              />
            </div>
            <Button
              onClick={handleCleanup}
              disabled={running !== null}
              className="min-h-[44px] font-medium"
            >
              {cleaning ? 'Deleting...' : 'Delete'}
            </Button>
          </div>
        </div>

        <div className="rounded-[12px] bg-card p-3 space-y-2">
          <h3 className="text-sm font-medium">Purge Archival Raw Packets</h3>
          <p className="text-[0.8125rem] text-muted-foreground">
            Deletes the raw packet bytes behind messages that are already decrypted and visible in
            chat. This frees space but removes packet-analysis availability for those messages. It
            does not affect displayed messages or future decryption.
          </p>
          <Button
            onClick={handlePurgeDecryptedRawPackets}
            disabled={running !== null}
            className="min-h-[44px] w-full font-medium"
          >
            {purgingDecryptedRaw ? 'Purging...' : 'Purge Archival Packets'}
          </Button>
        </div>
      </div>

      {/* ── DM Decryption ── */}
      <div className="space-y-3">
        <h3 className="text-base font-medium">DM Decryption</h3>
        <label className="flex items-center gap-3 cursor-pointer">
          <input
            type="checkbox"
            checked={autoDecryptOnAdvert}
            onChange={(e) => {
              const next = e.target.checked;
              const prev = autoDecryptOnAdvert;
              setAutoDecryptOnAdvert(next);
              void persistAppSettings({ auto_decrypt_dm_on_advert: next }, () =>
                setAutoDecryptOnAdvert(prev)
              );
            }}
            className="w-4 h-4 rounded border-input accent-primary"
          />
          <span className="text-sm">Auto-decrypt historical DMs when new contact advertises</span>
        </label>
        <p className="text-[0.8125rem] text-muted-foreground">
          When enabled, the server will automatically try to decrypt stored DM packets when a new
          contact sends an advertisement. This may cause brief delays on large packet backlogs.
        </p>
      </div>
      {confirmDialog}
    </div>
  );
}
