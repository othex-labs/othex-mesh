// Othex: the line under the composer: which radio sends (a quiet select, the one
// radio choice in the composer) and whether it is ready, and a "Switch to Auto"
// when the picked radio is offline (until the next refresh, so the pick comes back).
// Never switches by itself.

import { setChosenRadio, type OthexRadiosState } from '../radioChoice';
import { RadioPicker } from '../RadioPicker';
import { ToneDot } from '../ui';
import { chosenRadio, sendingRadioLine, type RadioPick } from './sendCapability';

export function ComposerFooter({
  radios,
  chosen,
  pick = null,
}: {
  radios: OthexRadiosState | null;
  chosen: number | null;
  /** Which radio auto would use, from the server. */
  pick?: RadioPick | null;
}) {
  const line = sendingRadioLine(radios, chosen, pick);
  if (!line) return null;
  const picked = chosenRadio(radios, chosen);
  const offerAuto = !!picked && !picked.online && !!radios?.radios.some((r) => r.online);
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2" data-testid="composer-radio">
      <span className="inline-flex items-center gap-1.5">
        <ToneDot tone={line.ready ? 'ok' : 'off'} />
        <RadioPicker compact />
        <span aria-live="polite">{line.status}</span>
      </span>
      {offerAuto && (
        <button
          type="button"
          onClick={() => setChosenRadio(null, { remember: false })}
          className="inline-flex min-h-[44px] items-center rounded-md px-2 text-[0.8125rem] text-primary hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          Switch to Auto
        </button>
      )}
    </span>
  );
}
