import { useEffect, useId, useState, type FormEvent } from 'react';

import { Button } from '../../components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog';
import { Input } from '../../components/ui/input';

import { openOthexPage } from '../navStore';
import { getRadiosState, RADIOS_URL, refreshRadios, type OthexRadio } from '../radioChoice';
import { DefaultRadioSetting } from '../settings/DefaultRadioSetting';
import { useRadios } from '../useRadios';
import { PageHeader } from '../ui';
import { RadioCard, RadioCardSkeleton, type CardRadio } from '../radio/RadioCard';
import { ago } from '../radio/radioFacts';

const PROFILE_URL = './api/othex/profile';
const PAGE_REFRESH_MS = 10_000;
const STALE_MS = 35_000;

async function send(url: string, method: string, body?: unknown): Promise<unknown> {
  const res = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `The server said no (${res.status}).`;
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (typeof data.detail === 'string') detail = data.detail;
      else if (Array.isArray(data.detail)) detail = 'Please check the fields and try again.';
    } catch {
      // keep the generic text
    }
    throw new Error(detail);
  }
  return res.json();
}

export function shortKey(key: string | null): string {
  if (!key) return 'Key not read yet';
  return key.length > 16 ? `${key.slice(0, 8)}…${key.slice(-4)}` : key;
}

export function lastSeenText(ts: number | null, now = Date.now() / 1000): string {
  if (!ts) return 'Never seen';
  const ago = Math.max(0, Math.round(now - ts));
  if (ago < 60) return 'Seen just now';
  if (ago < 3600) return `Seen ${Math.round(ago / 60)} min ago`;
  if (ago < 86400) return `Seen ${Math.round(ago / 3600)} h ago`;
  return `Seen ${new Date(ts * 1000).toLocaleDateString('en-US')}`;
}

function where(r: OthexRadio): string {
  if (r.transport === 'tcp') return `TCP ${r.address ?? ''}${r.port ? `:${r.port}` : ''}`;
  if (r.transport === 'serial') return `Serial ${r.address ?? ''}`;
  return `Bluetooth ${r.address ?? ''}`;
}

function CopyKey({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(t);
  }, [copied]);
  return (
    <Button
      type="button"
      variant="ghost"
      className="min-h-[44px] px-3 text-muted-foreground"
      aria-label="Copy public key"
      onClick={() => {
        void navigator.clipboard?.writeText(value).then(
          () => setCopied(true),
          () => setCopied(false)
        );
      }}
    >
      {copied ? 'Copied' : 'Copy'}
    </Button>
  );
}

function ProfileName({ name, onSaved }: { name: string | null; onSaved: () => void }) {
  const id = useId();
  const [value, setValue] = useState(name ?? '');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => setValue(name ?? ''), [name]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      await send(PROFILE_URL, 'PATCH', { name: value.trim() });
      setMsg('Saved.');
      onSaved();
    } catch (err) {
      setMsg((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const dirty = value.trim() !== (name ?? '') && value.trim().length > 0;

  return (
    <form onSubmit={save} className="mt-6">
      <label htmlFor={id} className="text-sm text-muted-foreground">
        Profile name
      </label>
      <div className="mt-1 flex gap-2">
        <Input
          id={id}
          value={value}
          maxLength={32}
          onChange={(e) => setValue(e.target.value)}
          className="min-h-[44px] flex-1"
          placeholder="Node name, for example Rowan"
        />
        <Button
          type="submit"
          disabled={busy || !dirty}
          className="min-h-[44px] disabled:opacity-40"
        >
          Save
        </Button>
      </div>
      <p className="mt-2 text-sm text-muted-foreground">
        Radios that use this node name share one chat history.
      </p>
      {msg && (
        <p role="status" className="mt-1 text-sm text-muted-foreground">
          {msg}
        </p>
      )}
    </form>
  );
}

/** The radio's own label, changed in place: it is what every switcher and list shows. */
function RenameRadio({ radio, onDone }: { radio: OthexRadio; onDone: () => void }) {
  const id = useId();
  const [value, setValue] = useState(radio.label);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const label = value.trim();

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      await send(`${RADIOS_URL}/${radio.id}`, 'PATCH', { label });
      await refreshRadios();
      onDone();
    } catch (err) {
      setMsg((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <form onSubmit={save} className="mt-2">
      <label htmlFor={id} className="text-sm text-muted-foreground">
        Name in this app
      </label>
      <div className="mt-1 flex flex-wrap gap-2">
        <Input
          id={id}
          value={value}
          maxLength={40}
          autoFocus
          onChange={(e) => setValue(e.target.value)}
          className="min-h-[44px] min-w-0 flex-1 basis-40"
        />
        <Button
          type="submit"
          disabled={busy || !label || label === radio.label}
          className="min-h-[44px] disabled:opacity-40"
        >
          Save
        </Button>
        <Button type="button" variant="ghost" className="min-h-[44px]" onClick={onDone}>
          Cancel
        </Button>
      </div>
      <p className="mt-1 text-sm text-muted-foreground">
        Only this app shows it. The radio keeps its node name.
      </p>
      {msg && (
        <p role="status" className="mt-1 text-sm text-muted-foreground">
          {msg}
        </p>
      )}
    </form>
  );
}

function RadioItem({
  radio,
  profileName,
  onRemove,
  stale,
}: {
  radio: CardRadio;
  profileName: string | null;
  onRemove: (r: OthexRadio) => void;
  stale: boolean;
}) {
  const [renaming, setRenaming] = useState(false);
  return (
    <RadioCard radio={radio} where={where(radio)} stale={stale}>
      <div className="mt-1 flex flex-wrap items-center gap-x-3 text-sm text-muted-foreground">
        <span className="font-mono" title={radio.pubkey ?? undefined}>
          {shortKey(radio.pubkey)}
        </span>
        {radio.pubkey && <CopyKey value={radio.pubkey} />}
      </div>
      {radio.name_matches_profile === false && (
        <p className="mt-1 text-sm text-muted-foreground">
          Its node name is {radio.name}, not {profileName}. Messages still go into this profile.
        </p>
      )}
      {!radio.online && radio.last_error && (
        <p className="mt-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">
          Last problem: {radio.last_error}
        </p>
      )}
      {renaming && <RenameRadio radio={radio} onDone={() => setRenaming(false)} />}
      {/* every radio's controls are one tap away */}
      <div className="mt-2 flex flex-wrap gap-x-1">
        <Button
          type="button"
          variant="ghost"
          className="min-h-[44px] px-3 font-normal text-primary"
          aria-label={`Radio controls for ${radio.label}`}
          onClick={() => openOthexPage({ page: 'radio', arg: String(radio.id) })}
        >
          Radio controls
        </Button>
        {!renaming && (
          <Button
            type="button"
            variant="ghost"
            className="min-h-[44px] px-3 font-normal text-muted-foreground"
            aria-label={`Rename ${radio.label}`}
            onClick={() => setRenaming(true)}
          >
            Rename
          </Button>
        )}
        {!radio.is_primary && (
          <Button
            type="button"
            variant="ghost"
            className="min-h-[44px] px-3 font-normal text-muted-foreground"
            onClick={() => onRemove(radio)}
          >
            Remove
          </Button>
        )}
      </div>
    </RadioCard>
  );
}

function AddRadio({ onAdded }: { onAdded: () => void }) {
  const ids = { label: useId(), transport: useId(), address: useId(), port: useId() };
  const [label, setLabel] = useState('');
  const [transport, setTransport] = useState<'tcp' | 'serial'>('tcp');
  const [address, setAddress] = useState('');
  const [port, setPort] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      await send(RADIOS_URL, 'POST', {
        label: label.trim(),
        transport,
        address: address.trim(),
        port: transport === 'tcp' && port ? Number(port) : null,
      });
      setLabel('');
      setAddress('');
      setPort('');
      setMsg('Added. It connects in the background.');
      onAdded();
    } catch (err) {
      setMsg((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const ready = label.trim() && address.trim() && (transport === 'serial' || port);

  return (
    <form onSubmit={submit} className="mt-10">
      <h2 className="text-base font-medium text-foreground">Add a radio</h2>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor={ids.label} className="text-sm text-muted-foreground">
            Name in this list
          </label>
          <Input
            id={ids.label}
            value={label}
            maxLength={40}
            onChange={(e) => setLabel(e.target.value)}
            className="mt-1 min-h-[44px]"
            placeholder="Truck radio"
          />
        </div>
        <div>
          <label htmlFor={ids.transport} className="text-sm text-muted-foreground">
            Connection
          </label>
          <select
            id={ids.transport}
            value={transport}
            onChange={(e) => setTransport(e.target.value as 'tcp' | 'serial')}
            className="mt-1 min-h-[44px] w-full rounded-md bg-background px-3 text-sm text-foreground"
          >
            <option value="tcp">Network (radio link or TCP)</option>
            <option value="serial">USB serial</option>
          </select>
        </div>
        <div>
          <label htmlFor={ids.address} className="text-sm text-muted-foreground">
            {transport === 'tcp' ? 'Address' : 'Serial port'}
          </label>
          <Input
            id={ids.address}
            value={address}
            onChange={(e) => setAddress(e.target.value)}
            className="mt-1 min-h-[44px]"
            placeholder={transport === 'tcp' ? '192.0.2.10' : '/dev/ttyUSB1'}
          />
        </div>
        {transport === 'tcp' && (
          <div>
            <label htmlFor={ids.port} className="text-sm text-muted-foreground">
              Port
            </label>
            <Input
              id={ids.port}
              value={port}
              inputMode="numeric"
              onChange={(e) => setPort(e.target.value.replace(/\D/g, '').slice(0, 5))}
              className="mt-1 min-h-[44px]"
              placeholder="5000"
            />
          </div>
        )}
      </div>
      <p className="mt-2 text-sm text-muted-foreground">
        Bluetooth radios join through a radio link: add the link&apos;s network address.
      </p>
      <Button type="submit" disabled={busy || !ready} className="mt-3 min-h-[44px]">
        Add radio
      </Button>
      {msg && (
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          {msg}
        </p>
      )}
    </form>
  );
}

/** Othex: the profile and its radios (Settings → Radios). */
export default function RadiosPage() {
  const data = useRadios();
  const [removing, setRemoving] = useState<OthexRadio | null>(null);
  const [removeMsg, setRemoveMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  // Othex: every answer from the server counts as an update (the list object is new)
  useEffect(() => {
    if (data) setUpdatedAt(Date.now());
  }, [data]);

  const reload = async () => {
    const before = getRadiosState();
    const after = await refreshRadios();
    setFailed(after === null || after === before);
    setNow(Date.now());
  };

  useEffect(() => {
    void reload();
    const t = window.setInterval(() => void reload(), PAGE_REFRESH_MS);
    return () => window.clearInterval(t);
  }, []);

  const stale = updatedAt !== null && now - updatedAt > STALE_MS;

  const confirmRemove = async () => {
    if (!removing) return;
    setBusy(true);
    try {
      await send(`${RADIOS_URL}/${removing.id}`, 'DELETE');
      setRemoveMsg(`${removing.label} was removed. Its messages stay in the history.`);
      setRemoving(null);
      await refreshRadios();
    } catch (err) {
      setRemoveMsg((err as Error).message);
      setRemoving(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto max-w-2xl px-4 py-6 md:px-6 md:py-8">
        <PageHeader title="My radios" summary="All radios here share one chat history." />
        {(stale || failed) && (
          <div
            className="mt-4 flex flex-wrap items-center gap-3 rounded-[10px] bg-card px-4 py-2"
            role="status"
            data-testid="othex-radios-stale"
          >
            <p className="min-w-0 flex-1 text-sm text-muted-foreground">
              {updatedAt
                ? `Could not reach the server. Showing the list from ${ago(updatedAt / 1000, now / 1000)}.`
                : 'Could not reach the server.'}
            </p>
            <Button className="min-h-[44px] font-normal" onClick={() => void reload()}>
              Retry
            </Button>
          </div>
        )}

        {data === null ? (
          <ul className="mt-6 space-y-3" aria-busy="true" aria-label="Loading radios">
            <RadioCardSkeleton />
            <RadioCardSkeleton />
          </ul>
        ) : (
          <>
            <ProfileName name={data.profile.name} onSaved={() => void refreshRadios()} />

            {data.read_only && (
              <p role="status" className="mt-6 text-sm text-muted-foreground">
                Listen only: the server has sending turned off. You can still add and remove radios;
                they listen without sending.
              </p>
            )}

            <div className="mt-10 flex items-baseline justify-between gap-3">
              <h2 className="text-base font-medium text-foreground">Radios in this profile</h2>
              {updatedAt && (
                <span className="text-xs text-muted-foreground" data-testid="othex-radios-updated">
                  Updated {ago(updatedAt / 1000, now / 1000)}
                </span>
              )}
            </div>
            <ul className="mt-3 space-y-3">
              {data.radios.map((r) => (
                <RadioItem
                  key={r.id}
                  radio={r}
                  stale={stale}
                  profileName={data.profile.name}
                  onRemove={(radio) => {
                    setRemoveMsg(null);
                    setRemoving(radio);
                  }}
                />
              ))}
            </ul>
            {removeMsg && (
              <p role="status" className="mt-2 text-sm text-muted-foreground">
                {removeMsg}
              </p>
            )}

            {data.radios.length > 1 && (
              <div className="mt-6 space-y-2">
                <DefaultRadioSetting />
                <p className="text-sm text-muted-foreground">
                  To message one of your radios from another, or the bot from any of them, send an
                  advert from both once (Radio controls, Announce), so each radio knows the other.
                </p>
              </div>
            )}

            <p className="mt-6 text-sm text-muted-foreground">{data.note}</p>

            <AddRadio onAdded={() => void refreshRadios()} />
          </>
        )}
      </div>

      <Dialog open={removing !== null} onOpenChange={(open) => !open && setRemoving(null)}>
        <DialogContent className="border-0">
          <DialogHeader>
            <DialogTitle className="font-medium">Remove {removing?.label}?</DialogTitle>
            <DialogDescription>
              Othex disconnects from this radio. Messages it already heard stay in the history. The
              radio itself is not changed.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter className="gap-2">
            <Button
              type="button"
              variant="ghost"
              className="min-h-[44px]"
              onClick={() => setRemoving(null)}
            >
              Keep it
            </Button>
            <Button
              type="button"
              className="min-h-[44px]"
              disabled={busy}
              onClick={() => void confirmRemove()}
            >
              Remove
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
