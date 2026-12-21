import { useState } from 'react';

import type { Channel } from '../../types';
import { useConfirm } from '../ConfirmDialog';
import { useOthexShellContext } from '../nav';
import { useOthexData, type RadioWriteStatus } from '../networkApi';
import type { OthexRadio } from '../radioChoice';
import { PageHeader, PageSkeleton, Section, SectionGroup } from '../ui';
import { useRadios } from '../useRadios';
import { BackupSection } from '../radio/BackupSection';
import { ConnectionSection, connectionSummary } from '../radio/ConnectionSection';
import {
  radioApi,
  useRadioPageState,
  type AutoAddSettings,
  type ConnectionState,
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
 * online it says which one (these controls always act on the main radio).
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

export default function RadioPage() {
  const shell = useOthexShellContext();
  const s = shell?.settingsProps;
  const page = useRadioPageState();
  const summary = useOthexData((signal) => radioApi.summary(false, signal), [], 60_000);
  const radios = useRadios();
  const { confirm, dialog } = useConfirm();
  const { form, set, adopt } = useRadioForm(s?.config ?? null, s?.appSettings ?? null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [conn, setConn] = useState<{ state: ConnectionState; at: number } | null>(null);
  const [autoAdd, setAutoAdd] = useState<AutoAddSettings | null>(null);

  if (!shell || !s) {
    return <PageSkeleton label="Loading radio controls" header rows={6} className="p-4 md:p-6" />;
  }

  // Fail closed: controls stay off until the server confirms writes are on.
  const lockNote = radioLockNote(page.writeStatus);
  const locked = lockNote !== null;
  const protect = page.protect === true;
  const radioName = radioDisplayName(s.config?.name, radios?.radios);
  const connected = Boolean(s.health?.radio_connected);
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
          locked,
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
    <div className="mx-auto max-w-3xl space-y-4 p-4 md:p-6" data-testid="othex-radio-page">
      <PageHeader title="Radio controls" summary="Every control asks before it sends." />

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

      <RadioSummaryCard
        config={s.config}
        health={s.health}
        summary={summary.data}
        radioName={radioName}
      />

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
          {ctx ? <AutoAddSection ctx={ctx} onRead={setAutoAdd} /> : waiting}
        </Section>
        <Section
          id="backup"
          title="Backup"
          summary="Download what the radio holds, share link and QR"
        >
          <BackupSection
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
      {dialog}
    </div>
  );
}
