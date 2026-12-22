import { useState } from 'react';

import { Button } from '../../components/ui/button';
import type { Channel } from '../../types';
import { useConfirm, type ConfirmRequest } from '../ConfirmDialog';
import { useOthexShellContext, type OthexShell } from '../nav';
import { useOthexData, type RadioWriteStatus } from '../networkApi';
import { openOthexPage } from '../navStore';
import { type OthexRadio } from '../radioChoice';
import { PageRadioSwitcher } from '../RadioSwitcher';
import { PageHeader, PageSkeleton, Section, SectionGroup } from '../ui';
import { useChosenRadio, useRadios } from '../useRadios';
import { BackupSection } from '../radio/BackupSection';
import { ConnectionSection, connectionSummary } from '../radio/ConnectionSection';
import { UnreadNote } from '../radio/bits';
import { ExtraRadioControls } from '../radio/ExtraRadioControls';
import {
  radioApi,
  useRadioPageState,
  type AutoAddSettings,
  type ConnectionState,
  type RadioPageState,
} from '../radio/radioApi';
import { autoAddSummary } from '../radio/radioFacts';
import {
  AnnounceSection,
  AutoAddSection,
  DiscoverSection,
  groupSummary,
  IdentitySection,
  LocationSection,
  MessagingSection,
  RadioParamsSection,
  TelemetrySection,
  type RadioCtx,
} from '../radio/RadioSettingsSections';
import { RadioSummaryCard } from '../radio/RadioSummaryCard';
import { RepeaterTools, repeatersSummary } from '../radio/RepeaterTools';
import { SlotMap, slotSummary } from '../radio/SlotMap';
import { useRadioForm } from '../radio/useRadioForm';

export { REPEATER_QUICK_COMMANDS } from '../radio/RepeaterTools';

/** Thrown when the user says no; core shows it as the form's error line. */
export class NotSentError extends Error {
  constructor() {
    super('Cancelled. Nothing was sent to the radio.');
    this.name = 'NotSentError';
  }
}

const READ_ONLY_REASON =
  'The radio is connected read-only (listen only), so these controls are switched off on the server. ' +
  'Readings and the packet feed still work.';

export const PROTECTED_LINE =
  'Protected: this radio keeps its own contacts and channels. Sending, adverts, settings and one channel slot at a time still work.';

/** Why the write controls are off; null when writes are confirmed on. */
export function radioLockNote(status: RadioWriteStatus): string | null {
  if (status === 'writable') return null;
  if (status === 'read_only') return READ_ONLY_REASON;
  if (status === 'loading')
    return 'Checking whether the radio accepts changes. Controls stay off until the server answers.';
  return 'Could not check whether the radio accepts changes, so these controls stay off. Reload the page to try again.';
}

/**
 * The name the page uses for the radio it controls. With several radios
 * online it says which one (the main radio; other radios have their own controls).
 */
export function radioDisplayName(
  configName: string | null | undefined,
  radios: Pick<OthexRadio, 'online' | 'is_primary' | 'label'>[] | null | undefined
): string {
  const name = configName || 'this radio';
  const online = (radios ?? []).filter((r) => r.online);
  if (online.length < 2) return name;
  const main = online.find((r) => r.is_primary);
  return main && main.label && main.label !== name
    ? `${name} (${main.label})`
    : `${name} (main radio)`;
}

export const SECTION_ORDER = [
  'announce',
  'discover',
  'repeaters',
  'slots',
  'identity',
  'params',
  'location',
  'telemetry',
  'messaging',
  'autoadd',
  'backup',
  'connection',
] as const;

/**
 * Radio controls for one radio at a time. `arg` is the radio's id in the profile
 * (#othex/radio/2); without it the page opens on the radio that sends, else the main one.
 */
export default function RadioPage({ arg }: { arg?: string }) {
  const shell = useOthexShellContext();
  const page = useRadioPageState();
  const list = useRadios();
  const chosen = useChosenRadio();
  const { confirm, dialog } = useConfirm();

  const wanted = arg ? Number(arg) : chosen;
  const radios = list?.radios ?? [];
  // An old link, or the radio was removed meanwhile: say so, never show another radio's controls
  const gone = arg !== undefined && arg !== '' && !radios.some((r) => r.id === wanted);
  const shown = gone
    ? null
    : (radios.find((r) => r.id === wanted) ?? radios.find((r) => r.is_primary) ?? null);

  if (!shell || (wanted !== null && list === null)) {
    return <PageSkeleton label="Loading radio controls" header rows={6} className="p-4 md:p-6" />;
  }

  // Fail closed: controls stay off until the server confirms writes are on.
  const lockNote = radioLockNote(page.writeStatus);
  const locked = lockNote !== null;
  const protect = page.protect === true;

  return (
    <div className="mx-auto max-w-3xl space-y-4 p-4 md:p-6" data-testid="othex-radio-page">
      <PageHeader title="Radio controls" summary="Every control asks before it sends." />

      <PageRadioSwitcher
        radios={radios}
        value={shown?.id ?? null}
        onChange={(id) => openOthexPage({ page: 'radio', arg: String(id) })}
      />

      {protect && (
        <p className="text-sm text-muted-foreground" data-testid="othex-radio-protected">
          {PROTECTED_LINE}
        </p>
      )}

      {locked && (
        <p
          className="rounded-[10px] bg-card px-4 py-3 text-sm text-muted-foreground"
          role="status"
          data-testid="othex-radio-readonly"
          data-state={page.writeStatus}
        >
          {lockNote}
        </p>
      )}

      {gone ? (
        <div className="space-y-3 rounded-[10px] bg-card px-4 py-3" role="status">
          <p className="text-sm">This radio is no longer in your profile.</p>
          <Button variant="outline" onClick={() => openOthexPage({ page: 'radio' })}>
            Open radio controls
          </Button>
        </div>
      ) : shown && !shown.is_primary ? (
        <ExtraRadioControls
          key={shown.id}
          radio={shown}
          shell={shell}
          locked={locked}
          protect={protect}
          confirm={confirm}
        />
      ) : (
        <MainRadioControls
          shell={shell}
          page={page}
          radios={radios}
          locked={locked}
          protect={protect}
          confirm={confirm}
        />
      )}
      {dialog}
    </div>
  );
}

function MainRadioControls({
  shell,
  page,
  radios,
  locked,
  protect,
  confirm,
}: {
  shell: OthexShell;
  page: RadioPageState;
  radios: OthexRadio[];
  locked: boolean;
  protect: boolean;
  confirm: (req: ConfirmRequest) => Promise<boolean>;
}) {
  const s = shell.settingsProps;
  const summary = useOthexData((signal) => radioApi.summary(false, signal), [], 60_000);
  const { form, set, adopt } = useRadioForm(s.config ?? null, s.appSettings ?? null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [conn, setConn] = useState<{ state: ConnectionState; at: number } | null>(null);
  const [autoAdd, setAutoAdd] = useState<AutoAddSettings | null>(null);

  const radioName = radioDisplayName(s.config?.name, radios);
  const connected = Boolean(s.health?.radio_connected);
  // without settings from before it is a failed read only once the radio is set up
  const readable = connected && (s.config !== null || !s.health?.radio_initializing);
  const unread = readable ? s.configError : null;
  // a pause/resume answer wins until the next summary read
  const connection =
    conn && conn.at >= (summary.updatedAt ?? 0) ? conn.state : (summary.data?.connection ?? null);
  const channels: Channel[] = shell.sidebarProps.channels;
  const contacts = shell.sidebarProps.contacts;

  const ctx: RadioCtx | null =
    s.config && form
      ? {
          form,
          set,
          adopt,
          config: s.config,
          app: s.appSettings,
          s,
          locked: locked || Boolean(unread),
          protect,
          scheduler: page.scheduler ?? summary.data?.scheduler ?? null,
          radioName,
          connected,
          confirm,
        }
      : null;

  const waiting = <PageSkeleton label="Waiting for the radio settings" rows={3} />;
  const slotsMap = summary.data?.slots;

  return (
    <>
      <RadioSummaryCard
        config={s.config}
        health={s.health}
        summary={summary.data}
        radioName={radioName}
      />
      {unread && (
        <UnreadNote
          reason={unread}
          shown={s.config !== null}
          onRetry={() => void s.onReadConfig?.()}
        />
      )}

      <SectionGroup openId={openId} onOpenChange={setOpenId}>
        <Section
          id="announce"
          title="Announce"
          summary={ctx ? groupSummary(ctx, 'announce') : undefined}
        >
          {ctx ? <AnnounceSection ctx={ctx} /> : waiting}
        </Section>
        <Section
          id="discover"
          title="Discover"
          summary="Mesh discovery and regions from nearby repeaters"
        >
          {ctx ? (
            <DiscoverSection ctx={ctx} onReviewRegions={() => setOpenId('messaging')} />
          ) : (
            waiting
          )}
        </Section>
        <Section id="repeaters" title="Repeaters" summary={repeatersSummary(contacts)}>
          <RepeaterTools
            contacts={contacts}
            confirm={confirm}
            disabled={locked}
            me={{ name: s.config?.name || 'This radio', publicKey: s.config?.public_key ?? null }}
          />
        </Section>
        <Section
          id="slots"
          title="Channel slots"
          summary={
            slotsMap && slotsMap.total != null
              ? `${slotsMap.used ?? '?'} of ${slotsMap.total} used`
              : slotSummary(null)
          }
        >
          <SlotMap channels={channels} confirm={confirm} locked={locked} radioName={radioName} />
        </Section>
        <Section
          id="identity"
          title="Identity"
          summary={ctx ? groupSummary(ctx, 'identity') : undefined}
        >
          {ctx ? <IdentitySection ctx={ctx} /> : waiting}
        </Section>
        <Section
          id="params"
          title="Radio parameters"
          summary={ctx ? groupSummary(ctx, 'params') : undefined}
        >
          {ctx ? <RadioParamsSection ctx={ctx} /> : waiting}
        </Section>
        <Section
          id="location"
          title="Location"
          summary={ctx ? groupSummary(ctx, 'location') : undefined}
        >
          {ctx ? <LocationSection ctx={ctx} /> : waiting}
        </Section>
        <Section
          id="telemetry"
          title="Telemetry sharing"
          summary={ctx ? groupSummary(ctx, 'telemetry') : undefined}
        >
          {ctx ? <TelemetrySection ctx={ctx} /> : waiting}
        </Section>
        <Section
          id="messaging"
          title="Messaging"
          summary={ctx ? groupSummary(ctx, 'messaging') : undefined}
        >
          {ctx ? <MessagingSection ctx={ctx} /> : waiting}
        </Section>
        <Section id="autoadd" title="Auto-add contacts" summary={autoAddSummary(autoAdd)}>
          {ctx ? (
            <AutoAddSection key={ctx.config.public_key} ctx={ctx} onRead={setAutoAdd} />
          ) : (
            waiting
          )}
        </Section>
        <Section
          id="backup"
          title="Backup"
          summary="Download what the radio holds, share link and QR"
        >
          <BackupSection
            key={s.config?.public_key ?? ''}
            radioName={radioName}
            confirm={confirm}
            device={s.config?.public_key ?? null}
          />
        </Section>
        <Section
          id="connection"
          title="Connection"
          summary={connectionSummary(s.health, connection)}
        >
          <ConnectionSection
            health={s.health}
            conn={connection}
            radioName={radioName}
            confirm={confirm}
            onChanged={(c) => {
              setConn({ state: c, at: Date.now() });
              summary.retry();
            }}
          />
        </Section>
      </SectionGroup>
    </>
  );
}
