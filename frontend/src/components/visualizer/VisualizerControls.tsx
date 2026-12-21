import { useEffect, useState } from 'react';

import { FieldRow, Section, SectionGroup, SwitchRow } from '@/othex/ui';
import { VIZ_PRIMARY_BUTTON, VIZ_QUIET_BUTTON } from './buttonStyles';

interface VisualizerControlsProps {
  /** Kept for older callers; the Controls sheet now decides when this shows. */
  showControls?: boolean;
  /** Kept for older callers; the Controls sheet now decides when this shows. */
  setShowControls?: (value: boolean) => void;
  fullScreen?: boolean;
  onFullScreenChange?: (fullScreen: boolean) => void;
  showAmbiguousPaths: boolean;
  setShowAmbiguousPaths: (value: boolean) => void;
  showAmbiguousNodes: boolean;
  setShowAmbiguousNodes: (value: boolean) => void;
  useAdvertPathHints: boolean;
  setUseAdvertPathHints: (value: boolean) => void;
  collapseLikelyKnownSiblingRepeaters: boolean;
  setCollapseLikelyKnownSiblingRepeaters: (value: boolean) => void;
  splitAmbiguousByTraffic: boolean;
  setSplitAmbiguousByTraffic: (value: boolean) => void;
  observationWindowSec: number;
  setObservationWindowSec: (value: number) => void;
  pruneStaleNodes: boolean;
  setPruneStaleNodes: (value: boolean) => void;
  pruneStaleMinutes: number;
  setPruneStaleMinutes: (value: number) => void;
  letEmDrift: boolean;
  setLetEmDrift: (value: boolean) => void;
  autoOrbit: boolean;
  setAutoOrbit: (value: boolean) => void;
  chargeStrength: number;
  setChargeStrength: (value: number) => void;
  particleSpeedMultiplier: number;
  setParticleSpeedMultiplier: (value: number) => void;
  nodeCount: number;
  linkCount: number;
  onExpandContract: () => void;
  onClearAndReset: () => void;
  /** Camera back to the default framing. */
  onResetView?: () => void;
  /** Switch to the Legend sheet. */
  onShowLegend?: () => void;
  /** The system asks for reduced motion (orbit and packet animation pause). */
  reducedMotion?: boolean;
}

const NUMBER_INPUT =
  'min-h-11 w-16 rounded-othex bg-surface-3 px-2 text-center text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';
const RANGE_INPUT = 'h-11 w-full cursor-pointer accent-primary';

function onOff(value: boolean): string {
  return value ? 'on' : 'off';
}

/** Body of the Controls sheet: summary and actions first, settings nested one group at a time. */
export function VisualizerControls({
  fullScreen,
  onFullScreenChange,
  showAmbiguousPaths,
  setShowAmbiguousPaths,
  showAmbiguousNodes,
  setShowAmbiguousNodes,
  useAdvertPathHints,
  setUseAdvertPathHints,
  collapseLikelyKnownSiblingRepeaters,
  setCollapseLikelyKnownSiblingRepeaters,
  splitAmbiguousByTraffic,
  setSplitAmbiguousByTraffic,
  observationWindowSec,
  setObservationWindowSec,
  pruneStaleNodes,
  setPruneStaleNodes,
  pruneStaleMinutes,
  setPruneStaleMinutes,
  letEmDrift,
  setLetEmDrift,
  autoOrbit,
  setAutoOrbit,
  chargeStrength,
  setChargeStrength,
  particleSpeedMultiplier,
  setParticleSpeedMultiplier,
  nodeCount,
  linkCount,
  onExpandContract,
  onClearAndReset,
  onResetView,
  onShowLegend,
  reducedMotion = false,
}: VisualizerControlsProps) {
  const [observationWindowInput, setObservationWindowInput] = useState(
    String(observationWindowSec)
  );
  const [pruneWindowInput, setPruneWindowInput] = useState(String(pruneStaleMinutes));

  useEffect(() => {
    setObservationWindowInput(String(observationWindowSec));
  }, [observationWindowSec]);

  useEffect(() => {
    setPruneWindowInput(String(pruneStaleMinutes));
  }, [pruneStaleMinutes]);

  const timingSummary = `Listen ${observationWindowSec} s · ${
    pruneStaleNodes ? `recent ${pruneStaleMinutes} min` : 'all nodes'
  } · ${particleSpeedMultiplier}x speed`;
  const nodesSummary = `Ambiguous repeaters ${onOff(showAmbiguousPaths)} · senders ${onOff(
    showAmbiguousNodes
  )}`;
  const layoutSummary = `Drift ${onOff(letEmDrift)} · orbit ${onOff(
    autoOrbit && !reducedMotion
  )} · repulsion ${Math.abs(chargeStrength)}`;

  return (
    <div className="flex flex-col gap-3">
      <div className="text-xs text-muted-foreground">
        {nodeCount} node{nodeCount === 1 ? '' : 's'} · {linkCount} link{linkCount === 1 ? '' : 's'}
      </div>

      {(onResetView || onShowLegend) && (
        <div className="flex flex-wrap gap-2">
          {onResetView && (
            <button type="button" onClick={onResetView} className={VIZ_PRIMARY_BUTTON}>
              Reset view
            </button>
          )}
          {onShowLegend && (
            <button type="button" onClick={onShowLegend} className={VIZ_QUIET_BUTTON}>
              Legend
            </button>
          )}
        </div>
      )}

      {onFullScreenChange && (
        <SwitchRow
          name="Show packet feed sidebar"
          hint="The packet list beside the graph"
          checked={!fullScreen}
          onCheckedChange={(checked) => onFullScreenChange(!checked)}
        />
      )}

      <SectionGroup defaultOpenId="viz-timing">
        <Section id="viz-timing" title="Timing" summary={timingSummary} className="bg-surface-3">
          <FieldRow
            label="Ack/echo listen window:"
            hint="How long to wait for copies of a packet via other paths before animating"
            htmlFor="observation-window-3d"
            layout="inline"
          >
            <span className="flex items-center gap-2">
              <input
                id="observation-window-3d"
                type="number"
                inputMode="numeric"
                min="1"
                max="60"
                value={observationWindowInput}
                onChange={(e) => {
                  const nextValue = e.target.value;
                  setObservationWindowInput(nextValue);
                  if (nextValue === '') return;
                  const parsed = Number.parseInt(nextValue, 10);
                  if (Number.isNaN(parsed)) return;
                  setObservationWindowSec(Math.max(1, Math.min(60, parsed)));
                }}
                onBlur={() => {
                  const parsed = Number.parseInt(observationWindowInput, 10);
                  const nextValue = Number.isNaN(parsed)
                    ? observationWindowSec
                    : Math.max(1, Math.min(60, parsed));
                  setObservationWindowInput(String(nextValue));
                  if (nextValue !== observationWindowSec) {
                    setObservationWindowSec(nextValue);
                  }
                }}
                className={NUMBER_INPUT}
              />
              <span className="text-xs text-muted-foreground" aria-hidden="true">
                sec
              </span>
            </span>
          </FieldRow>

          <SwitchRow
            name="Only show recently heard/in-a-path nodes"
            hint="Remove nodes with no traffic within the window to keep the mesh manageable"
            checked={pruneStaleNodes}
            onCheckedChange={setPruneStaleNodes}
          />
          {pruneStaleNodes && (
            <FieldRow label="Window:" htmlFor="prune-window" layout="inline" className="pl-4">
              <span className="flex items-center gap-2">
                <input
                  id="prune-window"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={60}
                  value={pruneWindowInput}
                  onChange={(e) => {
                    const nextValue = e.target.value;
                    setPruneWindowInput(nextValue);
                    if (nextValue === '') return;
                    const parsed = Number.parseInt(nextValue, 10);
                    if (Number.isNaN(parsed)) return;
                    if (parsed >= 1 && parsed <= 60) setPruneStaleMinutes(parsed);
                  }}
                  onBlur={() => {
                    const parsed = Number.parseInt(pruneWindowInput, 10);
                    const nextValue =
                      Number.isNaN(parsed) || parsed < 1 || parsed > 60
                        ? pruneStaleMinutes
                        : parsed;
                    setPruneWindowInput(String(nextValue));
                    if (nextValue !== pruneStaleMinutes) {
                      setPruneStaleMinutes(nextValue);
                    }
                  }}
                  className={NUMBER_INPUT}
                />
                <span className="text-xs text-muted-foreground" aria-hidden="true">
                  min
                </span>
              </span>
            </FieldRow>
          )}

          <FieldRow
            label={`Packet speed: ${particleSpeedMultiplier}x`}
            hint={
              reducedMotion
                ? 'Packets are not animated while your system asks for reduced motion'
                : 'How fast packets travel along links'
            }
            htmlFor="viz-packet-speed"
          >
            <input
              id="viz-packet-speed"
              type="range"
              min="1"
              max="5"
              step="0.5"
              value={particleSpeedMultiplier}
              onChange={(e) => setParticleSpeedMultiplier(parseFloat(e.target.value))}
              className={RANGE_INPUT}
            />
          </FieldRow>
        </Section>

        <Section id="viz-nodes" title="Nodes shown" summary={nodesSummary} className="bg-surface-3">
          <SwitchRow
            name="Show ambiguous repeaters"
            hint="Placeholder nodes for repeaters when the 1-byte prefix matches several contacts"
            checked={showAmbiguousPaths}
            onCheckedChange={setShowAmbiguousPaths}
          />
          <SwitchRow
            name="Show ambiguous sender/recipient"
            hint="Placeholder nodes for senders and recipients when only a 1-byte prefix is known"
            checked={showAmbiguousNodes}
            onCheckedChange={setShowAmbiguousNodes}
          />
          <SwitchRow
            name="Use repeater advert-path identity hints"
            hint="Use stored repeater advert paths to label likely identities of ambiguous repeaters"
            checked={useAdvertPathHints}
            onCheckedChange={setUseAdvertPathHints}
            disabled={!showAmbiguousPaths}
          />
          <SwitchRow
            name="Collapse likely sibling repeaters"
            hint="Merge an ambiguous repeater into a known sibling with the same likely identity and next hop"
            checked={collapseLikelyKnownSiblingRepeaters}
            onCheckedChange={setCollapseLikelyKnownSiblingRepeaters}
            disabled={!showAmbiguousPaths || !useAdvertPathHints}
          />
          <SwitchRow
            name="Heuristically group repeaters by traffic pattern"
            hint="Split ambiguous repeaters by their prev→next traffic; needs enough traffic"
            checked={splitAmbiguousByTraffic}
            onCheckedChange={setSplitAmbiguousByTraffic}
            disabled={!showAmbiguousPaths}
          />
        </Section>

        <Section
          id="viz-layout"
          title="Layout and motion"
          summary={layoutSummary}
          className="bg-surface-3"
        >
          <SwitchRow
            name="Let 'em drift"
            hint="The graph keeps reorganizing itself into a better layout"
            checked={letEmDrift}
            onCheckedChange={setLetEmDrift}
          />
          <SwitchRow
            name="Orbit the mesh"
            hint={
              reducedMotion
                ? 'Paused while your system asks for reduced motion'
                : 'Slowly circle the camera around the mesh'
            }
            checked={autoOrbit}
            onCheckedChange={setAutoOrbit}
          />
          <FieldRow
            label={`Repulsion: ${Math.abs(chargeStrength)}`}
            hint="How strongly nodes push apart; higher spreads them out"
            htmlFor="viz-repulsion"
          >
            <input
              id="viz-repulsion"
              type="range"
              min="50"
              max="2500"
              value={Math.abs(chargeStrength)}
              onChange={(e) => setChargeStrength(-parseInt(e.target.value, 10))}
              className={RANGE_INPUT}
            />
          </FieldRow>
          <div className="flex flex-wrap gap-2 pt-2">
            <button
              type="button"
              onClick={onExpandContract}
              className={VIZ_QUIET_BUTTON}
              title="Expand nodes apart then contract back - can help untangle the graph"
            >
              Oooh Big Stretch!
            </button>
            <button
              type="button"
              onClick={onClearAndReset}
              className={VIZ_QUIET_BUTTON}
              title="Clear all nodes and links from the visualization - packets are preserved"
            >
              Clear &amp; Reset
            </button>
          </div>
        </Section>
      </SectionGroup>
    </div>
  );
}
