# Othex UI

Shared components for Othex Mesh pages. Import from `@/othex/ui` (or `../ui`).
They follow the Othex look: near-black surfaces, soft gray text, no bold (500 max),
filled deep-teal buttons, no divider lines, 10 px radius, 44 px tap targets.
They read theme tokens, so they also work in Othex light and the other themes.

Tones (`Tone`): `ok` | `warn` | `off` | `info`.

- `PageHeader` — `title` (one line; a long title ends in an ellipsis), `summary?` (up to two lines), `actions?`, `icon?`, `flush?` (no side padding, so the title lines up with the content below), `wrapTitle?` (a long title takes two lines before it is cut), `className?`.
- `StatTile` — `label`, `value`, `hint?`, `tone?` (dot before the label), `sparkline?` (slot), `className?`. The value never truncates; the sparkline shrinks to 40px and wraps under it; hints wrap to two lines. Lay tiles out with `TILE_GRID_3` / `TILE_GRID_4` (two columns on narrow panes, more while each tile keeps about 156px).
- `Sparkline` — `values: number[]` (oldest first), `width?`=80, `height?`=24, `tone?`='info', `label?` (aria), `className?`. Plain inline SVG.
- `Section` — `title`, `summary?` (shown while closed, up to two lines), `id?`, `defaultOpen?`, `open?`/`onOpenChange?`, `icon?`, `children`. 44 px header row with a chevron.
- `SectionGroup` — wraps Sections so one is open at a time. `defaultOpenId?`, `openId?`/`onOpenChange?` (controlled), `children`.
- `SwitchRow` — `name`, `hint?` (gray, under the name), `checked`, `onCheckedChange`, `disabled?`. Whole 44 px row toggles.
- `Switch` — `checked`, `onCheckedChange`, `disabled?`, `id?`, aria props. Use SwitchRow for settings.
- `FieldRow` — `label`, `hint?`, `htmlFor?`, `layout?` ('stack' | 'inline'), `error?`, `children` (the control).
- `ListEditor` — `items`, `onChange(items)`, `label` (aria), `placeholder?`, `addLabel?`, `emptyText?`, `validate?(v) => string | null`, `normalize?`, `disabled?`. Chips with remove, Enter adds, duplicates refused.
- `StatusPill` — `tone`, `children` (label).
- `EmptyState` — `icon?` (glyph), `text` (one line), `action?` (node).
- `PageSkeleton` — `rows?`=5, `label?`='Loading' (screen readers), `header?`=true. Calm pulse, no shimmer. Use instead of "Loading…" text.
- `Banner` — `tone?`='info', `children` (text), `action?` ({ label, onClick }). Card fill, muted text, tone dot; `warn` is announced as an alert.
- `ToneDot` — `tone`. `TONE_DOT` / `TONE_TEXT` map tones to classes.

Tokens (CSS, `hsl(var(--name))`): `--surface-1/2/3`, `--text`, `--text-muted`, `--text-faint`,
`--accent-teal`, `--ox-tone-ok/warn/off/info`, `--ox-switch-*`; `--othex-radius` (10px);
`.ox-body` gives 15 px body text on phones. Tailwind: `bg-surface-1/2/3`, `text-faint`, `rounded-othex`.
