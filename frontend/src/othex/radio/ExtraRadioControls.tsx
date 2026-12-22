import { useEffect, useMemo, useState } from 'react';

import type { RadioConfig } from '../../types';
import type { ConfirmRequest } from '../ConfirmDialog';
import type { OthexShell } from '../nav';
import { useOthexData } from '../networkApi';
import { refreshRadios, refreshRadiosAfterChange } from '../radioChoice';
import { PageSkeleton, Section, SectionGroup, StatTile } from '../ui';
import { Hint, UnreadNote } from './bits';
import { extraRadioOps, type AutoAddSettings } from './radioApi';
import { radioCardState, type CardRadio } from './RadioCard';
import { autoAddSummary, batteryPercent, batteryText, frequencyText } from './radioFacts';
import {
  AnnounceSection,
  AutoAddSection,
  groupSummary,
  IdentitySection,
  LocationSection,
  MessagingSection,
  RadioParamsSection,
  TelemetrySection,
  type RadioCtx,
} from './RadioSettingsSections';
import { SlotMap } from './SlotMap';
import { useRadioForm } from './useRadioForm';

function ofTotal(used: number | null | undefined, total: number | null | undefined): string {
  return used == null && total == null ? 'Not read yet' : `${used ?? '?'} of ${total ?? '?'}`;
}

function ExtraSummary({ radio, config }: { radio: CardRadio; config: RadioConfig | null }) {
  const state = radioCardState(radio);
  const [link, ...since] = state.text.split(' · ');
  const pct = batteryPercent(radio.battery_mv ?? null);
  return (
    <section
      aria-label="Radio summary"
      data-testid="othex-extra-radio-summary"
      className="space-y-2"
    >
      <div className="rounded-[10px] bg-card px-4 py-3">
        <p className="line-clamp-2 break-words text-lg text-foreground">{radio.label}</p>
        <p className="line-clamp-2 break-words text-sm text-muted-foreground">
          {[config ? config.name : radio.name, radio.model, radio.firmware]
            .filter(Boolean)
            .join(' · ') || 'Model not read yet'}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <StatTile
          label="Link"
          tone={state.tone}
          value={link}
          hint={since.join(' · ') || undefined}
          className="col-span-2"
        />
        <StatTile
          label="Battery"
          tone={pct == null ? undefined : pct < 20 ? 'warn' : 'ok'}
          value={pct == null ? '—' : `${pct}%`}
          hint={radio.battery_mv ? batteryText(radio.battery_mv).split(' · ')[1] : 'Not read yet'}
        />
        <StatTile
          label="Frequency"
          value={config ? `${config.radio.freq} MHz` : '—'}
          hint={config ? frequencyText(config.radio).split(' · ')[1] : undefined}
        />
        <StatTile
          label="TX power"
          value={config ? `${config.tx_power} dBm` : '—'}
          hint={config ? `max ${config.max_tx_power} dBm` : undefined}
        />
        <StatTile
          label="Contacts on radio"
          value={ofTotal(radio.contacts_used, radio.contacts_max)}
          hint="used"
        />
      </div>
    </section>
  );
}

/**
 * Othex: Radio controls for one of the profile's other radios (key it by radio id).
 * Same sections and confirms as the main radio, through that radio's own calls;
 * what belongs to the app or the main radio is left out.
 */
export function ExtraRadioControls({
  radio,
  shell,
  locked,
  protect,
  confirm,
}: {
  radio: CardRadio;
  shell: OthexShell;
  locked: boolean;
  protect: boolean;
  confirm: (req: ConfirmRequest) => Promise<boolean>;
}) {
  const ops = useMemo(() => extraRadioOps(radio.id), [radio.id]);
  const online = radio.online && radio.ready !== false;
  const read = useOthexData((signal) => ops.readConfig(signal), [ops], 60_000, {
    paused: !online,
  });
  // A save answers with what the radio holds afterwards; it wins until the next read.
  const [saved, setSaved] = useState<{ base: RadioConfig | null; config: RadioConfig } | null>(
    null
  );
  const config = saved && saved.base === read.data ? saved.config : read.data;
  const { form, set, adopt } = useRadioForm(config, null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [autoAdd, setAutoAdd] = useState<AutoAddSettings | null>(null);
  // Name and key of every confirm come from the same answer, never from the radio list
  const name = config
    ? config.name || `Radio ${config.public_key.slice(0, 8)} without a name`
    : radio.name;
  const radioName = name && name !== radio.label ? `${name} (${radio.label})` : radio.label;
  const { retry } = read;
  const listKey = radio.pubkey?.toLowerCase() ?? null;
  const configKey = config?.public_key.toLowerCase() ?? null;
  const swapped = online && listKey !== null && configKey !== null && listKey !== configKey;
  useEffect(() => {
    if (!swapped) return;
    void refreshRadios();
    retry();
  }, [swapped, listKey, configKey, retry]);
  const unread = online && config ? read.error : null;

  const ctx: RadioCtx | null =
    config && form
      ? {
          form,
          set,
          adopt,
          config,
          app: null,
          s: {
            ...shell.settingsProps,
            onSave: async (update) => {
              try {
                const now = await ops.saveConfig(config.public_key, update);
                setSaved({ base: read.data, config: now });
              } finally {
                // also after a refused or half-taken save: show what the radio holds now
                read.retry();
                void refreshRadiosAfterChange();
              }
            },
            onReboot: async () => {
              await ops.reboot(config.public_key);
              void refreshRadiosAfterChange();
            },
          },
          locked: locked || !online || swapped || Boolean(unread),
          protect,
          scheduler: null,
          radioName,
          connected: online,
          confirm,
          extra: ops,
        }
      : null;

  const summary = <ExtraSummary radio={radio} config={config} />;
  if (!ctx) {
    return (
      <>
        {summary}
        {!online ? (
          <p className="text-sm text-muted-foreground" role="status">
            {radio.label} is not connected. Its controls show up here when it is.
          </p>
        ) : read.error ? (
          <UnreadNote reason={read.error} shown={false} onRetry={retry} />
        ) : (
          <PageSkeleton label="Reading the radio settings" rows={6} />
        )}
      </>
    );
  }

  return (
    <>
      {summary}
      {!online && (
        <p className="text-sm text-muted-foreground" role="status">
          {radio.label} is not connected. These are its last known settings; they can be changed
          when it is back.
        </p>
      )}
      {swapped ? (
        <p className="text-sm text-muted-foreground" role="status">
          A different radio answers as {radio.label} now. Its controls unlock once it is read.
        </p>
      ) : (
        unread && <UnreadNote reason={unread} shown onRetry={retry} />
      )}
      <SectionGroup openId={openId} onOpenChange={setOpenId}>
        <Section id="announce" title="Announce" summary={groupSummary(ctx, 'announce')}>
          <AnnounceSection ctx={ctx} />
        </Section>
        <Section
          id="slots"
          title="Channel slots"
          summary={
            radio.slots_total != null
              ? `${radio.slots_used ?? '?'} of ${radio.slots_total} used`
              : 'Not read yet'
          }
        >
          <SlotMap
            channels={shell.sidebarProps.channels}
            confirm={confirm}
            locked={ctx.locked}
            radioName={radioName}
            radioId={radio.id}
          />
        </Section>
        <Section id="identity" title="Identity" summary={groupSummary(ctx, 'identity')}>
          <IdentitySection ctx={ctx} />
        </Section>
        <Section id="params" title="Radio parameters" summary={groupSummary(ctx, 'params')}>
          <RadioParamsSection ctx={ctx} />
        </Section>
        <Section id="location" title="Location" summary={groupSummary(ctx, 'location')}>
          <LocationSection ctx={ctx} />
        </Section>
        <Section id="telemetry" title="Telemetry sharing" summary={groupSummary(ctx, 'telemetry')}>
          <TelemetrySection ctx={ctx} />
        </Section>
        <Section id="messaging" title="Messaging" summary={groupSummary(ctx, 'messaging')}>
          <MessagingSection ctx={ctx} />
        </Section>
        <Section id="autoadd" title="Auto-add contacts" summary={autoAddSummary(autoAdd)}>
          <AutoAddSection key={config?.public_key} ctx={ctx} onRead={setAutoAdd} />
        </Section>
      </SectionGroup>
      <Hint>
        Discovery, repeater tools, backup and pausing the connection work through the main radio:
        switch to it above.
      </Hint>
    </>
  );
}
