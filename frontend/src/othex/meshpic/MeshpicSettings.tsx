// Othex: Settings > Images (meshpic).

import { cn } from '../../lib/utils';
import { MyUploads } from './MyUploads';
import { setMeshpicPrefs, useMeshpicPrefs } from './prefs';

const ROW = 'flex min-h-[44px] items-center gap-3 rounded-md px-2 py-2 hover:bg-muted/40';
const NOTE = 'text-xs leading-snug text-muted-foreground';

const MODES = [
  {
    autoLoad: false,
    label: 'Tap to load',
    note: 'Each image waits for a tap on "Show image". meshpic.org sees nothing until then.',
  },
  {
    autoLoad: true,
    label: 'Load automatically',
    note: 'Images show as messages arrive. meshpic.org sees this device’s internet address for each one.',
  },
];

export function MeshpicSettings({ className }: { className?: string }) {
  const prefs = useMeshpicPrefs();
  return (
    <div className={className}>
      <p className={cn(NOTE, 'px-2')}>
        Paste, drop or pick an image in the message box to send a short meshpic.org link. Anyone
        with the link can see the image until it is deleted.
      </p>
      <fieldset className="space-y-1">
        <legend className="px-2 pb-1 text-sm font-normal text-foreground">
          Previews of meshpic links (this device)
        </legend>
        {MODES.map((m) => (
          <label key={String(m.autoLoad)} className={cn(ROW, 'cursor-pointer')}>
            <input
              type="radio"
              name="othex-meshpic-autoload"
              className="h-5 w-5 shrink-0 accent-[hsl(var(--primary))]"
              checked={prefs.autoLoad === m.autoLoad}
              onChange={() => setMeshpicPrefs({ autoLoad: m.autoLoad })}
            />
            <span className="min-w-0">
              <span className="block text-sm text-foreground">{m.label}</span>
              <span className={cn(NOTE, 'block')}>{m.note}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <MyUploads className="px-2" />
    </div>
  );
}
