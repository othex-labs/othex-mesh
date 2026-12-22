import { useEffect, useRef, useState } from 'react';
import { MapPinned, Radio } from 'lucide-react';

import { Button } from '../../components/ui/button';
import { Input } from '../../components/ui/input';
import { toast } from '../../components/ui/sonner';
import type {
  AppSettings,
  AppSettingsUpdate,
  RadioAdvertMode,
  RadioConfig,
  RadioConfigUpdate,
  RadioDiscoveryTarget,
} from '../../types';
import { RADIO_PRESETS } from '../../utils/radioPresets';
import type { ConfirmRequest } from '../ConfirmDialog';
import type { OthexShell } from '../nav';
import { useOthexData } from '../networkApi';
import { hasManyRadios, refreshRadiosAfterChange } from '../radioChoice';
import { FieldRow, ListEditor, SwitchRow } from '../ui';
import { Chips, Hint, Inactive, PROTECTED_INACTIVE, SaveRow } from './bits';
import {
  MAIN_RADIO_OPS,
  radioApi,
  type AutoAddSettings,
  type AutoAddTypes,
  type RadioOps,
  type SchedulerCaps,
} from './radioApi';
import {
  advertIntervalSends,
  advertSends,
  ago,
  AUTOADD_TYPE_NAMES,
  autoAddChanges,
  autoAddDraft,
  describeAutoAddDiff,
  describeAppSettingsDiff,
  describeConfigDiff,
  maxHopsChips,
  presetName,
  privateKeyHelp,
  txPowerChips,
  txPowerError,
  type AutoAddDraft,
} from './radioFacts';
import { appUpdateFor, radioUpdateFor, type RadioForm, type RadioGroup } from './useRadioForm';

export type ShellSettings = OthexShell['settingsProps'];

/** Everything a Radio controls section needs from the page. */
export interface RadioCtx {
  form: RadioForm;
  set: <K extends keyof RadioForm>(key: K, value: RadioForm[K]) => void;
  /** Before a save: the group's fields take the radio's values afterwards. Returns undo. */
  adopt?: (group: RadioGroup) => () => void;
  config: RadioConfig;
  app: AppSettings | null;
  s: ShellSettings;
  /** Write controls off (read only, or the status is not known yet). */
  locked: boolean;
  protect: boolean;
  scheduler: SchedulerCaps | null;
  radioName: string;
  connected: boolean;
  confirm: (req: ConfirmRequest) => Promise<boolean>;
  /**
   * Set for one of the profile's other radios: its own calls. The sections then
   * leave out what belongs to the app or the main radio. Absent: the main radio.
   */
  extra?: RadioOps;
}

const opsOf = (ctx: RadioCtx): RadioOps => ctx.extra ?? MAIN_RADIO_OPS;

const CANCELLED = 'Cancelled. Nothing was sent to the radio.';

const GROUP_TITLE: Record<RadioGroup, string> = {
  identity: 'the name',
  params: 'radio parameters',
  location: 'the location',
  telemetry: 'telemetry sharing',
  messaging: 'messaging settings',
};

function errText(err: unknown): string {
  return err instanceof Error ? err.message : 'Something went wrong.';
}

/** Pending changes of one group: the radio part, the app part, or a plain error. */
function pending(ctx: RadioCtx, group: RadioGroup) {
  const r = radioUpdateFor(group, ctx.form, ctx.config);
  const a =
    group === 'messaging' && ctx.app
      ? appUpdateFor('messaging', ctx.form, ctx.app, { protect: ctx.protect })
      : { update: {} as AppSettingsUpdate, error: null };
  const error = r.error ?? a.error;
  const dirty =
    error !== null || Object.keys(r.update).length > 0 || Object.keys(a.update).length > 0;
  return { radio: r.update, app: a.update, error, dirty };
}

const OTHER_RADIO =
  'A different radio is connected now. Nothing was sent. Reload the page to see it.';
const PARAMS_CHANGED =
  'The radio parameters changed on the radio since this page read them. Nothing was written. Reload the page to see them.';

function sameRadioParams(a: RadioConfig['radio'], b: RadioConfig['radio']): boolean {
  return a.freq === b.freq && a.bw === b.bw && a.sf === b.sf && a.cr === b.cr;
}

/** One Save per group: asks once with a diff of everything it changes, then writes. */
function useGroupSave(ctx: RadioCtx, group: RadioGroup) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const p = pending(ctx, group);
  const save = async (reboot = false) => {
    setMessage(null);
    if (p.error) {
      setMessage(p.error);
      return;
    }
    const radio: RadioConfigUpdate = p.radio;
    const app: AppSettingsUpdate = p.app;
    const hasRadio = Object.keys(radio).length > 0;
    const hasApp = Object.keys(app).length > 0;
    const detail = [
      hasRadio ? describeConfigDiff(radio, ctx.config) : '',
      hasApp ? describeAppSettingsDiff(app, ctx.app) : '',
    ]
      .filter(Boolean)
      .join('\n');
    const ok = await ctx.confirm({
      title: `Save ${GROUP_TITLE[group]} on ${ctx.radioName}?`,
      sends:
        hasRadio || 'flood_scope' in app
          ? `This writes these settings to the radio${reboot ? ', then reboots it (it drops off for a few seconds)' : ''}:`
          : 'This saves these settings on the server. Nothing goes on air.',
      detail,
      confirmLabel: reboot ? 'Write and reboot' : 'Write settings',
    });
    if (!ok) {
      setMessage(CANCELLED);
      return;
    }
    setBusy(true);
    try {
      if (radio.radio) {
        // Frequency, bandwidth, spreading factor and coding rate are written as one set:
        // refuse if another device changed any of them since this page read them.
        const now = await opsOf(ctx).readConfig();
        if (!sameRadioParams(now.radio, ctx.config.radio)) {
          setMessage(PARAMS_CHANGED);
          return;
        }
      }
      if (hasRadio) {
        const undo = ctx.adopt?.(group);
        try {
          await ctx.s.onSave(
            // the server compares once more, right before it writes
            radio.radio ? { ...radio, radio_before: ctx.config.radio } : radio,
            ctx.config.public_key
          );
        } catch (err) {
          undo?.();
          throw err;
        }
      }
      // the region is written to the radio, so only to the one confirmed
      if ('flood_scope' in app) await ctx.s.onSaveAppSettings(app, ctx.config.public_key);
      else if (hasApp) await ctx.s.onSaveAppSettings(app);
      if (reboot) await ctx.s.onReboot(ctx.config.public_key);
      setMessage(
        reboot
          ? 'Saved. Reboot requested: the radio goes offline for a few seconds when it takes it.'
          : 'Saved.'
      );
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setBusy(false);
    }
  };
  const reboot = async () => {
    setMessage(null);
    const ok = await ctx.confirm({
      title: `Reboot ${ctx.radioName}?`,
      sends: 'This sends a reboot command. The radio drops off for a few seconds.',
      confirmLabel: 'Reboot',
    });
    if (!ok) {
      setMessage(CANCELLED);
      return;
    }
    setBusy(true);
    try {
      await ctx.s.onReboot(ctx.config.public_key);
      setMessage('Reboot requested. The radio goes offline for a few seconds when it takes it.');
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setBusy(false);
    }
  };
  return { busy, message, dirty: p.dirty, save, reboot };
}

const inputClass = 'h-11';

// ------------------------------------------------------------------ Announce

export function AnnounceSection({ ctx }: { ctx: RadioCtx }) {
  const [sending, setSending] = useState<RadioAdvertMode | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const advertDead = ctx.protect || ctx.scheduler?.periodic_advert === false;
  const advertUpdate = ctx.app
    ? appUpdateFor('announce', ctx.form, ctx.app, { protect: ctx.protect })
    : null;
  const last = ctx.app?.last_advert_time || null;

  const [advertMsg, setAdvertMsg] = useState<string | null>(null);
  // What the radio said after a refused advert, until the page reads its config again.
  const [fresh, setFresh] = useState<{ base: RadioConfig; config: RadioConfig } | null>(null);
  const shown = fresh && fresh.base === ctx.config ? fresh.config : ctx.config;

  const advertise = async (mode: RadioAdvertMode) => {
    setAdvertMsg(null);
    const ok = await ctx.confirm({
      title: mode === 'flood' ? 'Send a flood advert?' : 'Send a zero-hop advert?',
      sends: advertSends(mode, ctx.radioName, shown),
      confirmLabel: 'Send advert',
    });
    if (!ok) return;
    setSending(mode);
    try {
      // The server sends only if the radio and its location setting still match this confirm.
      await opsOf(ctx).advertise({
        mode,
        device: shown.public_key,
        location: shown.advert_location_source ?? 'current',
        lat: shown.lat,
        lon: shown.lon,
      });
      toast.success(mode === 'zero_hop' ? 'Zero-hop advert sent' : 'Flood advert sent');
    } catch (err) {
      setAdvertMsg(errText(err));
      const base = ctx.config;
      try {
        const now = await opsOf(ctx).readConfig();
        // Only this radio's own new values: another one is never taken over unseen.
        if (now.public_key === shown.public_key) setFresh({ base, config: now });
        else setAdvertMsg(OTHER_RADIO);
      } catch {
        // the next confirm keeps the values it has; the server still checks them
      }
    } finally {
      setSending(null);
    }
  };

  const saveInterval = async () => {
    if (!advertUpdate || !ctx.app) return;
    if (advertUpdate.error) return setMessage(advertUpdate.error);
    const ok = await ctx.confirm({
      title: 'Change the automatic advert interval?',
      sends: advertIntervalSends(ctx.scheduler),
      detail: describeAppSettingsDiff(advertUpdate.update, ctx.app),
      confirmLabel: 'Save',
    });
    if (!ok) return setMessage(CANCELLED);
    setBusy(true);
    try {
      await ctx.s.onSaveAppSettings(advertUpdate.update);
      setMessage('Saved.');
    } catch (err) {
      setMessage(errText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <Hint>
        {last ? `Last advert ${ago(last)}. ` : ''}Zero-hop reaches radios in direct range; flood is
        passed on by every repeater.
      </Hint>
      <div className="flex flex-wrap gap-2">
        {(['zero_hop', 'flood'] as RadioAdvertMode[]).map((mode) => (
          <Button
            key={mode}
            variant={mode === 'zero_hop' ? 'default' : 'secondary'}
            className="min-h-[44px] font-normal"
            disabled={ctx.locked || sending !== null || !ctx.connected}
            onClick={() => void advertise(mode)}
          >
            <Radio className="mr-2 h-4 w-4" aria-hidden="true" />
            {sending === mode
              ? 'Sending...'
              : mode === 'flood'
                ? 'Flood advert'
                : 'Zero-hop advert'}
          </Button>
        ))}
      </div>
      {!ctx.connected && <Hint>The radio is not connected.</Hint>}
      {advertMsg && <Hint>{advertMsg}</Hint>}
      {ctx.extra ? null : advertDead ? (
        <Inactive
          name="Periodic advertising interval"
          reason={
            ctx.protect
              ? PROTECTED_INACTIVE
              : 'Inactive: this server does not send scheduled adverts in listen-only mode.'
          }
        />
      ) : (
        <>
          <FieldRow
            label="Periodic advertising interval"
            hint="Hours between automatic flood adverts. 0 turns it off; 24 or more is kind to the mesh."
            htmlFor="othex-advert-hours"
          >
            <Input
              id="othex-advert-hours"
              type="number"
              min="0"
              inputMode="numeric"
              className={`${inputClass} w-28`}
              value={ctx.form.advertHours}
              onChange={(e) => ctx.set('advertHours', e.target.value)}
            />
          </FieldRow>
          <SaveRow
            busy={busy}
            dirty={Boolean(
              advertUpdate && (advertUpdate.error || Object.keys(advertUpdate.update).length)
            )}
            disabled={ctx.locked}
            onSave={() => void saveInterval()}
            message={message}
          />
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Discover

const DISCOVER: { target: RadioDiscoveryTarget; label: string; words: string }[] = [
  { target: 'repeaters', label: 'Repeaters', words: 'repeaters' },
  { target: 'sensors', label: 'Sensors', words: 'sensors' },
  { target: 'all', label: 'Both', words: 'repeaters and sensors' },
];

export function DiscoverSection({
  ctx,
  onReviewRegions,
}: {
  ctx: RadioCtx;
  onReviewRegions: () => void;
}) {
  const { s } = ctx;
  const [error, setError] = useState<string | null>(null);
  const sweep = s.meshDiscovery;
  const regions = s.regionDiscovery;

  const discover = async (target: RadioDiscoveryTarget, words: string) => {
    setError(null);
    const ok = await ctx.confirm({
      title: `Discover ${words}?`,
      sends: `This sends a discovery request on air and lists the ${words} that answer.`,
    });
    if (!ok) return;
    try {
      await s.onDiscoverMesh(target);
    } catch (err) {
      setError(errText(err));
    }
  };

  const discoverRegions = async () => {
    const keys = (sweep?.results ?? [])
      .filter((r) => r.node_type === 'repeater')
      .map((r) => r.public_key);
    const ok = await ctx.confirm({
      title: 'Ask repeaters for their regions?',
      sends: keys.length
        ? `This sends a region request to ${keys.length} repeater${keys.length === 1 ? '' : 's'} from the last discovery.`
        : 'This sends a region request to recently heard repeaters.',
    });
    if (!ok) return;
    try {
      await s.onDiscoverRegions(keys);
    } catch (err) {
      setError(errText(err));
    }
  };

  const addRegions = () => {
    if (!regions?.regions.length) return;
    const have = new Set(ctx.form.knownRegions.map((r) => r.toLowerCase()));
    const add = regions.regions.filter((r) => !have.has(r.toLowerCase()));
    if (!add.length) {
      toast.info('All found regions are already listed');
      return;
    }
    ctx.set('knownRegions', [...ctx.form.knownRegions, ...add]);
    toast.success(
      `Added ${add.length} region${add.length === 1 ? '' : 's'}. Review and Save in Messaging.`
    );
    onReviewRegions();
  };

  const off = ctx.locked || !ctx.connected;
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <p className="text-sm text-foreground">Mesh discovery</p>
        <Hint>Asks nearby repeaters and sensors to answer, then lists who did.</Hint>
        <div className="flex flex-wrap gap-2">
          {DISCOVER.map((d) => (
            <Button
              key={d.target}
              variant="secondary"
              className="min-h-[44px] font-normal"
              disabled={off || s.meshDiscoveryLoadingTarget !== null}
              onClick={() => void discover(d.target, d.words)}
            >
              {s.meshDiscoveryLoadingTarget === d.target ? 'Listening...' : d.label}
            </Button>
          ))}
        </div>
        {sweep && (
          <div className="space-y-1" data-testid="othex-discovery-results">
            <Hint>
              Last sweep: {sweep.results.length} node{sweep.results.length === 1 ? '' : 's'} in{' '}
              {sweep.duration_seconds.toFixed(0)} s
            </Hint>
            <ul className="space-y-1">
              {sweep.results.map((r) => (
                <li key={r.public_key} className="rounded-[10px] bg-surface-2 px-3 py-2">
                  <p className="truncate text-sm text-foreground">
                    {r.name ?? r.public_key.slice(0, 12)}{' '}
                    <span className="text-muted-foreground">· {r.node_type}</span>
                  </p>
                  <p className="text-xs text-muted-foreground">
                    Heard {r.heard_count}× · we hear {r.local_snr ?? '?'} dB · they hear{' '}
                    {r.remote_snr ?? '?'} dB
                  </p>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <div className="space-y-2">
        <p className="text-sm text-foreground">Discover regions</p>
        <Hint>
          Asks repeaters in direct range which regions they flood. Found names can be added to Known
          regions in Messaging.
        </Hint>
        <Button
          variant="secondary"
          className="min-h-[44px] font-normal"
          disabled={off || s.regionDiscoveryLoading}
          onClick={() => void discoverRegions()}
        >
          {s.regionDiscoveryLoading ? 'Asking repeaters...' : 'Discover regions'}
        </Button>
        {regions && (
          <div className="space-y-2">
            <Hint>
              {regions.repeaters_answered} of {regions.repeaters_queried} answered
              {regions.regions.length
                ? `: ${regions.regions.join(', ')}`
                : '. No regions reported.'}
            </Hint>
            {regions.regions.length > 0 && (
              <Button className="min-h-[44px] font-normal" onClick={addRegions}>
                Add to known regions
              </Button>
            )}
          </div>
        )}
      </div>
      {error && <Hint>{error}</Hint>}
    </div>
  );
}

// ------------------------------------------------------------------ Identity

export function IdentitySection({ ctx }: { ctx: RadioCtx }) {
  const g = useGroupSave(ctx, 'identity');
  // kept here: the fields below start anew when the radio has its new key
  const [keyMsg, setKeyMsg] = useState<string | null>(null);
  return (
    <div className="space-y-2">
      <FieldRow
        label="Radio name"
        htmlFor="othex-radio-name"
        hint="Shown to others in adverts and messages."
      >
        <Input
          id="othex-radio-name"
          className={inputClass}
          value={ctx.form.name}
          maxLength={32}
          onChange={(e) => ctx.set('name', e.target.value)}
        />
      </FieldRow>
      <SaveRow
        busy={g.busy}
        dirty={g.dirty}
        disabled={ctx.locked}
        onSave={() => void g.save()}
        message={g.message}
      />
      <FieldRow label="Public key" hint="Who this radio is on the mesh.">
        <p className="break-all font-mono text-xs text-muted-foreground select-text">
          {ctx.config.public_key}
        </p>
      </FieldRow>
      {/* a key typed for one radio is never kept for the next */}
      {ctx.extra ? null : (
        <PrivateKeyFields key={ctx.config.public_key} ctx={ctx} setKeyMsg={setKeyMsg} />
      )}
      {keyMsg && <Hint>{keyMsg}</Hint>}
    </div>
  );
}

/** Move an identity onto the main radio (never offered for another radio). */
function PrivateKeyFields({
  ctx,
  setKeyMsg,
}: {
  ctx: RadioCtx;
  setKeyMsg: (message: string | null) => void;
}) {
  const [key, setKey] = useState('');
  const [keyBusy, setKeyBusy] = useState(false);
  const help = privateKeyHelp(key);

  const setPrivateKey = async () => {
    // Bound to the radio shown here: the server refuses if another one is connected.
    const device = ctx.config.public_key;
    const ok = await ctx.confirm({
      title: `Replace the identity of ${ctx.radioName}?`,
      sends: `This writes a new private key to the radio whose public key starts ${device.slice(0, 12)}, then reboots it. It gets a new public key and other radios will see it as a new node.`,
      confirmLabel: 'Replace key and reboot',
    });
    if (!ok) return setKeyMsg(CANCELLED);
    setKeyBusy(true);
    try {
      await radioApi.replacePrivateKey(device, key.trim());
      setKey('');
      setKeyMsg(
        'Key set. Reboot requested: the radio goes offline for a few seconds when it takes it.'
      );
    } catch (err) {
      setKeyMsg(errText(err));
    } finally {
      // also after an error: the radio may have taken the key. Show who it is now.
      if (hasManyRadios()) void refreshRadiosAfterChange();
      await ctx.s.onReadConfig?.();
      setKeyBusy(false);
    }
  };
  return (
    <>
      <FieldRow
        label="Set a private key"
        htmlFor="othex-private-key"
        hint="Only to move an identity onto this radio. Write only: it is never shown here."
      >
        <Input
          id="othex-private-key"
          type="password"
          autoComplete="off"
          spellCheck={false}
          className={`${inputClass} font-mono`}
          value={key}
          onChange={(e) => setKey(e.target.value)}
          placeholder="Private key (hex)"
        />
      </FieldRow>
      <Hint>{help.text}</Hint>
      {help.ready && (
        <Button
          variant="secondary"
          className="min-h-[44px] font-normal"
          disabled={ctx.locked || keyBusy}
          onClick={() => void setPrivateKey()}
        >
          {keyBusy ? 'Setting and rebooting...' : 'Set private key and reboot'}
        </Button>
      )}
    </>
  );
}

// ------------------------------------------------------------------ Radio parameters

export function RadioParamsSection({ ctx }: { ctx: RadioCtx }) {
  const g = useGroupSave(ctx, 'params');
  const { form, set, config } = ctx;
  const preset =
    presetName(Number(form.freq), Number(form.bw), Number(form.sf), Number(form.cr)) ?? 'custom';
  const txErr = txPowerError(form.txPower, config.max_tx_power);
  const num = (key: 'freq' | 'bw' | 'sf' | 'cr', label: string, unit?: string) => (
    <FieldRow label={unit ? `${label} (${unit})` : label} htmlFor={`othex-${key}`}>
      <Input
        id={`othex-${key}`}
        type="number"
        step="any"
        inputMode="decimal"
        className={inputClass}
        value={form[key]}
        onChange={(e) => set(key, e.target.value)}
      />
    </FieldRow>
  );
  return (
    <div className="space-y-1">
      <FieldRow
        label="Preset"
        htmlFor="othex-preset"
        hint="All radios that talk to each other need the same values."
      >
        <select
          id="othex-preset"
          value={preset}
          onChange={(e) => {
            const p = RADIO_PRESETS.find((x) => x.name === e.target.value);
            if (!p) return;
            set('freq', String(p.freq));
            set('bw', String(p.bw));
            set('sf', String(p.sf));
            set('cr', String(p.cr));
          }}
          className="h-11 w-full rounded-[10px] bg-surface-2 px-3 text-sm text-foreground"
        >
          <option value="custom">Custom</option>
          {RADIO_PRESETS.map((p) => (
            <option key={p.name} value={p.name}>
              {p.name}
            </option>
          ))}
        </select>
      </FieldRow>
      <div className="grid grid-cols-2 gap-x-3">
        {num('freq', 'Frequency', 'MHz')}
        {num('bw', 'Bandwidth', 'kHz')}
        {num('sf', 'Spreading factor')}
        {num('cr', 'Coding rate')}
      </div>
      <FieldRow
        label="TX power (dBm)"
        htmlFor="othex-tx-power"
        hint={`This radio allows up to ${config.max_tx_power} dBm. Lower power is kinder to batteries and neighbors.`}
        error={txErr}
      >
        <div className="space-y-2">
          <Input
            id="othex-tx-power"
            type="number"
            inputMode="numeric"
            max={config.max_tx_power}
            className={`${inputClass} w-28`}
            value={form.txPower}
            onChange={(e) => set('txPower', e.target.value)}
          />
          <Chips
            label="TX power presets"
            value={Number(form.txPower)}
            onChange={(v) => set('txPower', String(v))}
            options={txPowerChips(config.max_tx_power).map((p) => ({
              value: p,
              label: p === config.max_tx_power ? `${p} max` : String(p),
            }))}
          />
        </div>
      </FieldRow>
      {config.path_hash_mode_supported && (
        <FieldRow
          label="Path hash size"
          hint="Every radio and repeater on a route must support the size you pick; older firmware drops 2 and 3 byte paths."
        >
          <Chips
            label="Path hash size"
            value={form.pathHashMode}
            onChange={(v) => set('pathHashMode', v)}
            options={[
              { value: '0', label: '1 byte · 63 hops' },
              { value: '1', label: '2 bytes · 32 hops' },
              { value: '2', label: '3 bytes · 21 hops' },
            ]}
          />
        </FieldRow>
      )}
      <SaveRow
        busy={g.busy}
        dirty={g.dirty}
        disabled={ctx.locked}
        onSave={() => void g.save()}
        message={g.message}
        extra={
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal disabled:opacity-40"
            disabled={g.busy || ctx.locked || !ctx.connected}
            onClick={() => void (g.dirty ? g.save(true) : g.reboot())}
          >
            {g.dirty ? 'Save and reboot' : 'Reboot'}
          </Button>
        }
      />
      <Hint>Some radios only use new parameters after a reboot.</Hint>
    </div>
  );
}

// ------------------------------------------------------------------ Location

export function LocationSection({ ctx }: { ctx: RadioCtx }) {
  const g = useGroupSave(ctx, 'location');
  const [locating, setLocating] = useState(false);
  const { form, set } = ctx;
  const device = ctx.config.public_key;
  // The answer takes seconds; it belongs to the radio shown when it was asked for.
  const shownDevice = useRef<string | null>(null);
  useEffect(() => {
    shownDevice.current = device;
    return () => {
      shownDevice.current = null;
    };
  }, [device]);
  const locate = () => {
    if (!navigator.geolocation) {
      toast.error('This browser cannot read a location');
      return;
    }
    setLocating(true);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLocating(false);
        if (shownDevice.current !== device) return;
        set('lat', pos.coords.latitude.toFixed(6));
        set('lon', pos.coords.longitude.toFixed(6));
      },
      (err) => {
        setLocating(false);
        toast.error('No location', { description: err.message });
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  };
  return (
    <div className="space-y-1">
      <div className="grid grid-cols-2 gap-x-3">
        <FieldRow label="Latitude" htmlFor="othex-lat">
          <Input
            id="othex-lat"
            type="number"
            step="any"
            inputMode="decimal"
            className={inputClass}
            value={form.lat}
            onChange={(e) => set('lat', e.target.value)}
          />
        </FieldRow>
        <FieldRow label="Longitude" htmlFor="othex-lon">
          <Input
            id="othex-lon"
            type="number"
            step="any"
            inputMode="decimal"
            className={inputClass}
            value={form.lon}
            onChange={(e) => set('lon', e.target.value)}
          />
        </FieldRow>
      </div>
      <Button
        type="button"
        variant="secondary"
        className="min-h-[44px] font-normal"
        disabled={locating}
        onClick={locate}
      >
        <MapPinned className="mr-2 h-4 w-4" aria-hidden="true" />
        {locating ? 'Finding you...' : 'Use this device’s location'}
      </Button>
      <SwitchRow
        name="Include location in adverts"
        hint="Adverts then carry the position the radio holds (the one set here, or its own GPS)."
        checked={form.advertLocation === 'current'}
        onCheckedChange={(on) => set('advertLocation', on ? 'current' : 'off')}
      />
      <SaveRow
        busy={g.busy}
        dirty={g.dirty}
        disabled={ctx.locked}
        onSave={() => void g.save()}
        message={g.message}
      />
    </div>
  );
}

// ------------------------------------------------------------------ Telemetry sharing

const MODES = [
  { value: 0, label: 'Deny' },
  { value: 1, label: 'Per contact' },
  { value: 2, label: 'Allow all' },
];

export function TelemetrySection({ ctx }: { ctx: RadioCtx }) {
  const g = useGroupSave(ctx, 'telemetry');
  const { form, set } = ctx;
  const row = (key: 'telBase' | 'telLoc' | 'telEnv', label: string) => (
    <FieldRow label={label}>
      <Chips label={label} value={form[key]} onChange={(v) => set(key, v)} options={MODES} />
    </FieldRow>
  );
  return (
    <div className="space-y-1">
      <Hint>
        What this radio answers when another node asks for its telemetry. Per contact uses the
        permission set on each contact.
      </Hint>
      {row('telBase', 'Battery and basics')}
      {row('telLoc', 'Location')}
      {row('telEnv', 'Environment sensors')}
      <SaveRow
        busy={g.busy}
        dirty={g.dirty}
        disabled={ctx.locked}
        onSave={() => void g.save()}
        message={g.message}
      />
    </div>
  );
}

// ------------------------------------------------------------------ Messaging

export function MessagingSection({ ctx }: { ctx: RadioCtx }) {
  const g = useGroupSave(ctx, 'messaging');
  const { form, set } = ctx;
  return (
    <div className="space-y-1">
      <SwitchRow
        name="Extra direct ACK"
        hint="The radio sends one extra acknowledgement for direct messages it receives."
        checked={form.multiAcks}
        onCheckedChange={(on) => set('multiAcks', on)}
      />
      {ctx.extra ? (
        <Hint>Resending, regions and the contact limit are set in the main radio's controls.</Hint>
      ) : (
        <SharedMessagingFields ctx={ctx} />
      )}
      <SaveRow
        busy={g.busy}
        dirty={g.dirty}
        disabled={ctx.locked}
        onSave={() => void g.save()}
        message={g.message}
      />
    </div>
  );
}

/** Messaging settings that belong to the app, saved with the main radio's. */
function SharedMessagingFields({ ctx }: { ctx: RadioCtx }) {
  const { form, set } = ctx;
  const hwMax = ctx.s.health?.radio_device_info?.max_contacts ?? null;
  return (
    <>
      <SwitchRow
        name="Resend unheard channel messages"
        hint="If no repeater echoes a channel message within 2 s, it is sent again, up to three times within 30 s, and it stops as soon as one is heard. Repeaters drop a copy they already have. With analyzer lookups on (Settings, Mesh analyzer), it waits for the first lookup, about 10 s, and stops if the mesh heard the message."
        checked={form.autoResend}
        onCheckedChange={(on) => set('autoResend', on)}
      />
      <FieldRow
        label="Flood scope (region)"
        htmlFor="othex-flood-scope"
        hint="Tags outgoing flood messages with a region. Empty sends plain flood. Channels can override it."
      >
        <Input
          id="othex-flood-scope"
          className={inputClass}
          value={form.floodScope}
          placeholder="Region name"
          onChange={(e) => set('floodScope', e.target.value)}
        />
      </FieldRow>
      <FieldRow label="Known regions" hint="Names used to label region-tagged packets you receive.">
        <ListEditor
          items={form.knownRegions}
          onChange={(items) => set('knownRegions', items)}
          label="Known regions"
          placeholder="Region name"
          addLabel="Add"
          emptyText="No regions yet."
        />
      </FieldRow>
      {ctx.protect ? (
        <Inactive name="Max contacts on radio" reason={PROTECTED_INACTIVE} />
      ) : (
        <FieldRow
          label="Max contacts on radio"
          htmlFor="othex-max-contacts"
          hint={`Favorites load first; the server refills to about 80% and offloads near 95%.${hwMax ? ` This radio holds up to ${hwMax}.` : ''}`}
        >
          <Input
            id="othex-max-contacts"
            type="number"
            min="1"
            max="1000"
            inputMode="numeric"
            className={`${inputClass} w-28`}
            value={form.maxContacts}
            onChange={(e) => set('maxContacts', e.target.value)}
          />
        </FieldRow>
      )}
    </>
  );
}

// ------------------------------------------------------------------ Auto-add contacts

const AUTOADD_TYPE_HINTS: Record<keyof AutoAddTypes, string> = {
  chat: 'People on chat radios.',
  repeater: 'Radios that pass messages on.',
  room: 'Shared message boards.',
  sensor: 'Nodes that only send readings.',
};

/** The radio's own rules for nodes it hears for the first time, read from the radio. */
export function AutoAddSection({
  ctx,
  onRead,
}: {
  ctx: RadioCtx;
  /** The values the group shows, for the closed section's summary. */
  onRead?: (settings: AutoAddSettings | null) => void;
}) {
  const q = useOthexData((signal) => opsOf(ctx).autoadd(signal), [], undefined, {
    paused: !ctx.connected,
  });
  // A save answers with what the radio holds afterwards; it wins until the next read.
  const [saved, setSaved] = useState<{
    base: AutoAddSettings | null;
    value: AutoAddSettings;
  } | null>(null);
  const shown = saved && saved.base === q.data ? saved.value : q.data;
  const [edit, setEdit] = useState<{ base: AutoAddSettings; draft: AutoAddDraft } | null>(null);
  const draft = shown ? (edit && edit.base === shown ? edit.draft : autoAddDraft(shown)) : null;
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => onRead?.(shown), [shown, onRead]);

  if (!shown || !draft) {
    return (
      <div className="space-y-2">
        <Hint>
          {!ctx.connected
            ? 'The radio is not connected. Its auto-add settings are read from the radio.'
            : q.error
              ? q.error
              : 'Reading the auto-add settings from the radio...'}
        </Hint>
        {ctx.connected && q.error ? (
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal"
            onClick={q.retry}
          >
            Read again
          </Button>
        ) : null}
      </div>
    );
  }

  const change = (next: Partial<AutoAddDraft>) => {
    setMessage(null);
    setEdit({ base: shown, draft: { ...draft, ...next } });
  };
  const changes = autoAddChanges(shown, draft);
  const dirty = Object.keys(changes).length > 0;
  const typesApply = draft.every !== true;

  const save = async () => {
    setMessage(null);
    // The values shown were read from one radio; the confirm must name that one.
    const device = shown.device ?? ctx.config.public_key;
    if (device.toLowerCase() !== ctx.config.public_key.toLowerCase()) {
      setMessage(OTHER_RADIO);
      q.retry();
      return;
    }
    const ok = await ctx.confirm({
      title: `Save the auto-add settings on ${ctx.radioName}?`,
      sends: ctx.protect
        ? 'This writes these settings to the radio, once. Nothing else on the radio changes:'
        : 'This writes these settings to the radio:',
      detail: describeAutoAddDiff(shown, draft),
      confirmLabel: 'Write settings',
    });
    if (!ok) return setMessage(CANCELLED);
    setBusy(true);
    try {
      const res = await opsOf(ctx).saveAutoadd({
        device,
        seen: {
          config: shown.config,
          max_hops: shown.max_hops,
          adds_every_type: shown.adds_every_type,
        },
        ...changes,
      });
      setSaved({ base: q.data, value: res });
      setMessage(res.status === 'unchanged' ? 'The radio already has these settings.' : 'Saved.');
    } catch (err) {
      setMessage(errText(err));
      q.retry(); // show what the radio holds now
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-1">
      <Hint>
        What the radio does with a node it hears for the first time. Read from the radio{' '}
        {ago(shown.read_at)}.
      </Hint>
      {q.error ? (
        // A failed re-read keeps the last values on screen; they may be stale, so no save.
        <Hint>
          {`The radio did not answer the last read: ${q.error} These are the values from before. Read again before saving.`}
        </Hint>
      ) : null}
      {draft.every === null ? (
        <Inactive name="Add every type" reason="This radio does not report this setting." />
      ) : (
        <SwitchRow
          name="Add every type"
          hint="On: the radio adds every new node it hears. Off: only the types switched on below."
          checked={draft.every}
          onCheckedChange={(on) => change({ every: on })}
        />
      )}
      {/* 1.2.0: said once here, not under each of the four types */}
      {typesApply ? null : (
        <p className="pb-1 text-xs text-muted-foreground" data-testid="othex-autoadd-types-note">
          Turn off Add every type to choose individual types.
        </p>
      )}
      {(Object.keys(AUTOADD_TYPE_NAMES) as (keyof AutoAddTypes)[]).map((k) => (
        <SwitchRow
          key={k}
          name={AUTOADD_TYPE_NAMES[k]}
          hint={AUTOADD_TYPE_HINTS[k]}
          checked={draft.types[k]}
          disabled={!typesApply}
          onCheckedChange={(on) => change({ types: { ...draft.types, [k]: on } })}
        />
      ))}
      <SwitchRow
        name="Overwrite oldest when full"
        hint={`When the contact list is full, a new node replaces the contact that changed longest ago. Favorites are never replaced. Off: no new contacts once the list is full.${
          shown.server_sets_overwrite ? ' The server turns this on when it loads contacts.' : ''
        }`}
        checked={draft.overwrite}
        onCheckedChange={(on) => change({ overwrite: on })}
      />
      {draft.maxHops === null ? (
        <Inactive name="Maximum hops" reason="This radio does not report a distance limit." />
      ) : (
        <FieldRow
          label="Maximum hops"
          hint="Nodes heard over more repeaters than this are not added, whatever the type."
        >
          <Chips
            label="Maximum hops"
            value={draft.maxHops}
            onChange={(v) => change({ maxHops: v })}
            options={maxHopsChips(shown.max_hops)}
            className="grid grid-cols-2 min-[400px]:grid-cols-3 sm:flex sm:flex-wrap"
          />
        </FieldRow>
      )}
      {ctx.protect ? (
        <Hint>
          Protected: saving writes only these settings to the radio, once, after you confirm. The
          server never changes them on its own.
        </Hint>
      ) : null}
      <SaveRow
        busy={busy}
        dirty={dirty}
        disabled={ctx.locked || !ctx.connected || Boolean(q.error)}
        onSave={() => void save()}
        message={message}
        extra={
          <Button
            type="button"
            variant="secondary"
            className="min-h-[44px] font-normal"
            disabled={busy || q.loading || !ctx.connected}
            onClick={() => {
              setMessage(null);
              setEdit(null);
              q.retry();
            }}
          >
            Read again
          </Button>
        }
      />
    </div>
  );
}

/** One-line summaries for closed sections. */
export function groupSummary(ctx: RadioCtx, group: RadioGroup | 'announce'): string {
  const { form, config } = ctx;
  switch (group) {
    case 'identity':
      return `${config.name} · ${config.public_key.slice(0, 8).toUpperCase()}`;
    case 'params':
      return `${config.radio.freq} MHz · ${presetName(config.radio.freq, config.radio.bw, config.radio.sf, config.radio.cr) ?? `SF ${config.radio.sf}`} · ${config.tx_power} dBm`;
    case 'location':
      return `${config.lat.toFixed(4)}, ${config.lon.toFixed(4)} · ${(config.advert_location_source ?? 'current') === 'current' ? 'in adverts' : 'not in adverts'}`;
    case 'telemetry': {
      const m = (v: number | undefined) => MODES[v ?? 0]?.label ?? '?';
      return `Battery ${m(config.telemetry_mode_base)} · location ${m(config.telemetry_mode_loc).toLowerCase()} · sensors ${m(config.telemetry_mode_env).toLowerCase()}`;
    }
    case 'messaging':
      if (ctx.extra) return `Extra direct ACK ${config.multi_acks_enabled ? 'on' : 'off'}`;
      return `Scope ${ctx.app?.flood_scope || 'none'} · ${ctx.app?.known_regions?.length ?? 0} known regions${form.multiAcks ? ' · extra ACK' : ''}`;
    case 'announce': {
      if (ctx.extra) return 'Tell other radios this one is here';
      const last = ctx.app?.last_advert_time;
      return last ? `Last advert ${ago(last)}` : 'No advert sent from this app yet';
    }
  }
}
