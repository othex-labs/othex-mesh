import { useState } from 'react';

import { toast } from '../../components/ui/sonner';
import { hasManyRadios, saveDefaultRadio } from '../radioChoice';
import { FieldRow } from '../ui';
import { useRadios } from '../useRadios';

const AUTO = 'auto';

/** Othex: the radio every device sends with until another one is picked on it. */
export function DefaultRadioSetting() {
  const radios = useRadios();
  const [busy, setBusy] = useState(false);
  if (!radios || !hasManyRadios(radios)) return null;
  const id = radios.default_radio_id ?? null;
  const known = id !== null && radios.radios.some((r) => r.id === id);

  const save = async (value: string) => {
    setBusy(true);
    try {
      await saveDefaultRadio(value === AUTO ? null : Number(value));
      toast.success('Default radio saved');
    } catch (err) {
      toast.error('The default radio was not saved', {
        description: err instanceof Error ? err.message : undefined,
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <FieldRow
      label="Default radio"
      htmlFor="othex-default-radio"
      hint="Sends your messages on every device, until you pick another radio on that device (at the top or under the message box)."
    >
      <select
        id="othex-default-radio"
        value={known ? String(id) : AUTO}
        disabled={busy}
        onChange={(e) => void save(e.target.value)}
        className="h-11 w-full rounded-[10px] bg-surface-2 px-3 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <option value={AUTO}>Best radio (auto)</option>
        {radios.radios.map((r) => (
          <option key={r.id} value={String(r.id)}>
            {r.label}
          </option>
        ))}
      </select>
    </FieldRow>
  );
}
