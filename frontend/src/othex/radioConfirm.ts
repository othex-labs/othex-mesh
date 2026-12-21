import type {
  AppSettings,
  AppSettingsUpdate,
  RadioConfig,
  RadioAdvertMode,
  RadioConfigUpdate,
  RadioDiscoveryTarget,
  RadioTraceHopRequest,
  RadioTraceResponse,
} from '../types';
import { api } from '../api';
import { confirmRadioAction, NOT_SENT_MESSAGE, type ConfirmRequest } from './ConfirmDialog';
import type { SchedulerCaps } from './radio/radioApi';
import {
  advertIntervalSends,
  advertSends,
  describeAppSettingsDiff,
  describeConfigDiff,
} from './radio/radioFacts';

/** Othex: the radio-section handlers that send to or change the radio. */
export interface RadioSectionHandlers {
  onSave: (update: RadioConfigUpdate) => Promise<void>;
  onSaveAppSettings: (update: AppSettingsUpdate) => Promise<void>;
  onSetPrivateKey: (key: string) => Promise<void>;
  onReboot: () => Promise<void>;
  onDisconnect: () => Promise<void>;
  onReconnect: () => Promise<void>;
  onAdvertise: (mode: RadioAdvertMode) => Promise<void>;
  onDiscoverMesh: (target: RadioDiscoveryTarget) => Promise<void>;
  onDiscoverRegions: (publicKeys?: string[]) => Promise<void>;
}

const DISCOVER_LABEL: Record<RadioDiscoveryTarget, string> = {
  repeaters: 'repeaters',
  sensors: 'sensors',
  all: 'all nodes',
};

/** What the confirms can show besides the update: current values and the scheduler. */
export interface RadioConfirmContext {
  config?: RadioConfig | null;
  appSettings?: AppSettings | null;
  scheduler?: SchedulerCaps | null;
}

/**
 * Wraps the radio section's handlers so each one asks first (same wording as
 * the Radio page). Cancel sends nothing: forms that show an error line get
 * "Cancelled. Nothing was sent to the radio."; advert and region requests just stop.
 */
export function withRadioConfirms(
  h: RadioSectionHandlers,
  radioName: string | null | undefined,
  confirm: (req: ConfirmRequest) => Promise<boolean> = confirmRadioAction,
  ctx: RadioConfirmContext = {}
): RadioSectionHandlers {
  const name = radioName || 'this radio';
  const ask = async (req: ConfirmRequest) => {
    if (!(await confirm(req))) throw new Error(NOT_SENT_MESSAGE);
  };
  return {
    onSave: async (update) => {
      await ask({
        title: `Change settings on ${name}?`,
        sends: 'This writes these settings to the radio:',
        detail: describeConfigDiff(update, ctx.config),
        confirmLabel: 'Write settings',
      });
      await h.onSave(update);
    },
    onSaveAppSettings: async (update) => {
      if ('advert_interval' in update) {
        await ask({
          title: 'Change the automatic advert interval?',
          sends: advertIntervalSends(ctx.scheduler),
          detail: describeAppSettingsDiff(
            { advert_interval: update.advert_interval },
            ctx.appSettings
          ),
          confirmLabel: 'Save',
        });
      }
      if ('flood_scope' in update) {
        await ask({
          title: `Change the flood scope on ${name}?`,
          sends:
            'This sets the region tag the radio puts on outgoing flood messages. Repeaters that deny other regions may drop them.',
          detail: describeAppSettingsDiff({ flood_scope: update.flood_scope }, ctx.appSettings),
          confirmLabel: 'Save',
        });
      }
      await h.onSaveAppSettings(update);
    },
    onSetPrivateKey: async (key) => {
      await ask({
        title: 'Replace the radio identity?',
        sends:
          'This writes a new private key to the radio. It gets a new public key and other radios will see it as a new node.',
        confirmLabel: 'Replace key',
      });
      await h.onSetPrivateKey(key);
    },
    onReboot: async () => {
      await ask({
        title: `Reboot ${name}?`,
        sends: 'This sends a reboot command. The radio drops off for a few seconds.',
        confirmLabel: 'Reboot',
      });
      await h.onReboot();
    },
    onDisconnect: async () => {
      await ask({
        title: 'Pause the radio connection?',
        sends: 'Nothing goes on air. The server stops talking to the radio until you reconnect.',
        confirmLabel: 'Pause',
      });
      await h.onDisconnect();
    },
    onReconnect: async () => {
      await ask({
        title: 'Reconnect to the radio?',
        sends:
          "The server opens the radio link again. If writes are on, reconnecting may send the radio's normal startup advert.",
        confirmLabel: 'Reconnect',
      });
      await h.onReconnect();
    },
    onAdvertise: async (mode) => {
      const ok = await confirm({
        title: mode === 'flood' ? 'Send a flood advert?' : 'Send a zero-hop advert?',
        sends: advertSends(mode, name, ctx.config),
      });
      if (ok) await h.onAdvertise(mode);
    },
    onDiscoverMesh: async (target) => {
      await ask({
        title: `Discover ${DISCOVER_LABEL[target]}?`,
        sends: `This sends a discovery request on air and lists the ${DISCOVER_LABEL[target]} that answer.`,
      });
      await h.onDiscoverMesh(target);
    },
    onDiscoverRegions: async (keys) => {
      const ok = await confirm({
        title: 'Ask repeaters for their regions?',
        sends: keys?.length
          ? `This sends a region request to ${keys.length} repeater${keys.length === 1 ? '' : 's'} from the last discovery.`
          : 'This sends a region request to recently heard repeaters.',
      });
      if (ok) await h.onDiscoverRegions(keys);
    },
  };
}

/** Trace page: a path trace goes on air, so ask first. Cancel throws NOT_SENT_MESSAGE. */
export async function confirmedRadioTrace(
  hopHashBytes: 1 | 2 | 4,
  hops: RadioTraceHopRequest[]
): Promise<RadioTraceResponse> {
  const ok = await confirmRadioAction({
    title: 'Run this trace?',
    sends: `This sends a trace packet along ${hops.length} ${hops.length === 1 ? 'hop' : 'hops'} and waits for the signal reports.`,
    confirmLabel: 'Send trace',
  });
  if (!ok) throw new Error(NOT_SENT_MESSAGE);
  return api.requestRadioTrace(hopHashBytes, hops);
}
