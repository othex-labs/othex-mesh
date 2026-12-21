import { COLORS, PACKET_LEGEND_ITEMS } from '../../utils/visualizerUtils';
import { NODE_LEGEND_ITEMS } from './shared';
import { VIZ_QUIET_BUTTON } from './buttonStyles';

interface VisualizerLegendProps {
  /** Go back to the Controls sheet. */
  onBack?: () => void;
}

const SELECTED_COLOR = '#ffd700';

function LineSample({ color, dashed }: { color: string; dashed?: boolean }) {
  return (
    <svg width="28" height="8" viewBox="0 0 28 8" aria-hidden="true" className="shrink-0">
      <line
        x1="1"
        y1="4"
        x2="27"
        y2="4"
        stroke={color}
        strokeWidth="2"
        strokeDasharray={dashed ? '6 4' : undefined}
        strokeLinecap="round"
      />
    </svg>
  );
}

/** What the colors and lines on the graph mean. */
export function VisualizerLegend({ onBack }: VisualizerLegendProps) {
  return (
    <div className="flex flex-col gap-5">
      <section aria-labelledby="viz-legend-packets">
        <h3 id="viz-legend-packets" className="mb-2 text-xs font-normal text-faint">
          Packets
        </h3>
        <ul className="grid grid-cols-2 gap-x-4 gap-y-2">
          {PACKET_LEGEND_ITEMS.map((item) => (
            <li key={item.label} className="flex items-center gap-2">
              <span
                className="inline-flex h-5 min-w-7 items-center justify-center rounded-full px-1 text-[0.625rem] text-white"
                style={{ backgroundColor: item.color }}
                aria-hidden="true"
              >
                {item.label}
              </span>
              <span>{item.description}</span>
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="viz-legend-nodes">
        <h3 id="viz-legend-nodes" className="mb-2 text-xs font-normal text-faint">
          Nodes
        </h3>
        <ul className="grid grid-cols-2 gap-x-4 gap-y-2">
          {NODE_LEGEND_ITEMS.map((item) => (
            <li key={item.label} className="flex items-center gap-2">
              <span className="inline-flex w-7 justify-center" aria-hidden="true">
                <span
                  className="rounded-full"
                  style={{ width: item.size, height: item.size, backgroundColor: item.color }}
                />
              </span>
              <span>{item.label}</span>
            </li>
          ))}
        </ul>
      </section>

      <section aria-labelledby="viz-legend-links">
        <h3 id="viz-legend-links" className="mb-2 text-xs font-normal text-faint">
          Links
        </h3>
        <ul className="flex flex-col gap-2">
          <li className="flex items-center gap-2">
            <LineSample color={COLORS.link} />
            <span>Heard directly</span>
          </li>
          <li className="flex items-center gap-2">
            <LineSample color="#94a3b8" dashed />
            <span>Through a repeater we did not hear</span>
          </li>
          <li className="flex items-center gap-2">
            <LineSample color={SELECTED_COLOR} />
            <span>Selected node and its links</span>
          </li>
        </ul>
      </section>

      {onBack ? (
        <div>
          <button type="button" onClick={onBack} className={VIZ_QUIET_BUTTON}>
            Back to controls
          </button>
        </div>
      ) : null}
    </div>
  );
}
