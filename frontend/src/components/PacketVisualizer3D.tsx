import { useCallback, useEffect, useReducer, useRef, useState } from 'react';
import { SlidersHorizontal } from 'lucide-react';

import { api } from '../api';
import type { Contact, ContactAdvertPathSummary, RadioConfig, RawPacket } from '../types';
import { getVisualizerSettings, saveVisualizerSettings } from '../utils/visualizerSettings';
import { VIZ_PRIMARY_BUTTON } from './visualizer/buttonStyles';
import { VisualizerControls } from './visualizer/VisualizerControls';
import { VisualizerLegend } from './visualizer/VisualizerLegend';
import {
  resolveVisualizerNode,
  VisualizerNodeActions,
  VisualizerSheet,
} from './visualizer/VisualizerSheet';
import {
  VisualizerNodeDetails,
  VisualizerTooltip,
  getVisualizerNodeHeading,
} from './visualizer/VisualizerTooltip';
import { visualizerSheetReducer, type VisualizerSheetAction } from './visualizer/sheetState';
import { useCanHover } from './visualizer/useMediaQuery';
import { useReducedMotion } from '../othex/useReducedMotion';
import { useVisualizerData3D } from './visualizer/useVisualizerData3D';
import { useVisualizer3DScene } from './visualizer/useVisualizer3DScene';

interface PacketVisualizer3DProps {
  packets: RawPacket[];
  contacts: Contact[];
  config: RadioConfig | null;
  fullScreen?: boolean;
  onFullScreenChange?: (fullScreen: boolean) => void;
}

export function PacketVisualizer3D({
  packets,
  contacts,
  config,
  fullScreen,
  onFullScreenChange,
}: PacketVisualizer3DProps) {
  const containerRef = useRef<HTMLDivElement>(null);

  const [savedSettings] = useState(getVisualizerSettings);
  const [showAmbiguousPaths, setShowAmbiguousPaths] = useState(savedSettings.showAmbiguousPaths);
  const [showAmbiguousNodes, setShowAmbiguousNodes] = useState(savedSettings.showAmbiguousNodes);
  const [useAdvertPathHints, setUseAdvertPathHints] = useState(savedSettings.useAdvertPathHints);
  const [collapseLikelyKnownSiblingRepeaters, setCollapseLikelyKnownSiblingRepeaters] = useState(
    savedSettings.collapseLikelyKnownSiblingRepeaters
  );
  const [splitAmbiguousByTraffic, setSplitAmbiguousByTraffic] = useState(
    savedSettings.splitAmbiguousByTraffic
  );
  const [chargeStrength, setChargeStrength] = useState(savedSettings.chargeStrength);
  const [observationWindowSec, setObservationWindowSec] = useState(
    savedSettings.observationWindowSec
  );
  const [letEmDrift, setLetEmDrift] = useState(savedSettings.letEmDrift);
  const [particleSpeedMultiplier, setParticleSpeedMultiplier] = useState(
    savedSettings.particleSpeedMultiplier
  );
  const [autoOrbit, setAutoOrbit] = useState(savedSettings.autoOrbit);
  const [pruneStaleNodes, setPruneStaleNodes] = useState(savedSettings.pruneStaleNodes);
  const [pruneStaleMinutes, setPruneStaleMinutes] = useState(savedSettings.pruneStaleMinutes);
  const [repeaterAdvertPaths, setRepeaterAdvertPaths] = useState<ContactAdvertPathSummary[]>([]);

  useEffect(() => {
    saveVisualizerSettings({
      ...getVisualizerSettings(),
      showAmbiguousPaths,
      showAmbiguousNodes,
      useAdvertPathHints,
      collapseLikelyKnownSiblingRepeaters,
      splitAmbiguousByTraffic,
      chargeStrength,
      observationWindowSec,
      letEmDrift,
      particleSpeedMultiplier,
      pruneStaleNodes,
      pruneStaleMinutes,
      autoOrbit,
    });
  }, [
    showAmbiguousPaths,
    showAmbiguousNodes,
    useAdvertPathHints,
    collapseLikelyKnownSiblingRepeaters,
    splitAmbiguousByTraffic,
    chargeStrength,
    observationWindowSec,
    letEmDrift,
    particleSpeedMultiplier,
    pruneStaleNodes,
    pruneStaleMinutes,
    autoOrbit,
  ]);

  useEffect(() => {
    let cancelled = false;

    async function loadRepeaterAdvertPaths() {
      try {
        const data = await api.getRepeaterAdvertPaths(10);
        if (!cancelled) {
          setRepeaterAdvertPaths(data);
        }
      } catch (error) {
        if (!cancelled) {
          console.debug('Failed to load repeater advert path hints', error);
          setRepeaterAdvertPaths([]);
        }
      }
    }

    loadRepeaterAdvertPaths();
    return () => {
      cancelled = true;
    };
  }, [contacts.length]);

  const data = useVisualizerData3D({
    packets,
    contacts,
    config,
    repeaterAdvertPaths,
    showAmbiguousPaths,
    showAmbiguousNodes,
    useAdvertPathHints,
    collapseLikelyKnownSiblingRepeaters,
    splitAmbiguousByTraffic,
    chargeStrength,
    letEmDrift,
    particleSpeedMultiplier,
    observationWindowSec,
    pruneStaleNodes,
    pruneStaleMinutes,
  });

  const reducedMotion = useReducedMotion();
  const canHover = useCanHover();

  const { hoveredNodeId, pinnedNodeId, clearPinnedNode, resetView } = useVisualizer3DScene({
    containerRef,
    data,
    autoOrbit,
    reducedMotion,
  });

  // One sheet at a time: Controls, Legend or the selected node. The graph opens clean.
  const [sheet, dispatchSheet] = useReducer(visualizerSheetReducer, null);
  const changeSheet = useCallback(
    (action: VisualizerSheetAction) => {
      dispatchSheet(action);
      // Leaving the node sheet lets go of the selected node.
      clearPinnedNode();
    },
    [clearPinnedNode]
  );
  // Tapping a node opens its sheet; letting go closes it (derived during render).
  const [syncedPinnedId, setSyncedPinnedId] = useState(pinnedNodeId);
  if (syncedPinnedId !== pinnedNodeId) {
    setSyncedPinnedId(pinnedNodeId);
    dispatchSheet({ type: 'select-node', nodeId: pinnedNodeId });
  }

  const closeSheet = useCallback(() => changeSheet({ type: 'close' }), [changeSheet]);
  const nodeInfo = {
    activeNodeId: pinnedNodeId,
    canonicalNodes: data.canonicalNodes,
    canonicalNeighborIds: data.canonicalNeighborIds,
    renderedNodeIds: data.renderedNodeIds,
  };
  const nodeHeading = sheet === 'node' ? getVisualizerNodeHeading(nodeInfo) : null;
  // Othex 1.2.0: onward links only when the prefix names exactly one contact
  const pinnedNode = pinnedNodeId ? data.canonicalNodes.get(pinnedNodeId) : undefined;
  const nodeContact =
    sheet === 'node'
      ? resolveVisualizerNode(pinnedNodeId, contacts, pinnedNode?.isAmbiguous ?? true)
      : null;
  const showHoverCard = canHover && sheet === null && !pinnedNodeId && hoveredNodeId !== null;

  return (
    <div
      ref={containerRef}
      className="w-full h-full bg-background relative overflow-hidden"
      role="region"
      aria-label="3D mesh network visualizer showing radio nodes as colored spheres and packet transmissions as animated arcs between them"
    >
      <button
        type="button"
        onClick={() => changeSheet({ type: 'toggle', sheet: 'controls' })}
        aria-expanded={sheet === 'controls'}
        aria-controls="viz-sheet-controls"
        className={`absolute left-3 top-3 z-10 ${VIZ_PRIMARY_BUTTON}`}
      >
        <SlidersHorizontal className="h-4 w-4" aria-hidden="true" />
        Controls
      </button>

      {sheet === 'controls' && (
        <VisualizerSheet id="viz-sheet-controls" title="Controls" onClose={closeSheet}>
          <VisualizerControls
            fullScreen={fullScreen}
            onFullScreenChange={onFullScreenChange}
            showAmbiguousPaths={showAmbiguousPaths}
            setShowAmbiguousPaths={setShowAmbiguousPaths}
            showAmbiguousNodes={showAmbiguousNodes}
            setShowAmbiguousNodes={setShowAmbiguousNodes}
            useAdvertPathHints={useAdvertPathHints}
            setUseAdvertPathHints={setUseAdvertPathHints}
            collapseLikelyKnownSiblingRepeaters={collapseLikelyKnownSiblingRepeaters}
            setCollapseLikelyKnownSiblingRepeaters={setCollapseLikelyKnownSiblingRepeaters}
            splitAmbiguousByTraffic={splitAmbiguousByTraffic}
            setSplitAmbiguousByTraffic={setSplitAmbiguousByTraffic}
            observationWindowSec={observationWindowSec}
            setObservationWindowSec={setObservationWindowSec}
            pruneStaleNodes={pruneStaleNodes}
            setPruneStaleNodes={setPruneStaleNodes}
            pruneStaleMinutes={pruneStaleMinutes}
            setPruneStaleMinutes={setPruneStaleMinutes}
            letEmDrift={letEmDrift}
            setLetEmDrift={setLetEmDrift}
            autoOrbit={autoOrbit}
            setAutoOrbit={setAutoOrbit}
            chargeStrength={chargeStrength}
            setChargeStrength={setChargeStrength}
            particleSpeedMultiplier={particleSpeedMultiplier}
            setParticleSpeedMultiplier={setParticleSpeedMultiplier}
            nodeCount={data.stats.nodes}
            linkCount={data.stats.links}
            onExpandContract={data.expandContract}
            onClearAndReset={data.clearAndReset}
            onResetView={resetView}
            onShowLegend={() => changeSheet({ type: 'open', sheet: 'legend' })}
            reducedMotion={reducedMotion}
          />
        </VisualizerSheet>
      )}

      {sheet === 'legend' && (
        <VisualizerSheet id="viz-sheet-legend" title="Legend" onClose={closeSheet}>
          <VisualizerLegend onBack={() => changeSheet({ type: 'open', sheet: 'controls' })} />
        </VisualizerSheet>
      )}

      {sheet === 'node' && nodeHeading && (
        <VisualizerSheet
          id="viz-sheet-node"
          title={nodeHeading.title}
          summary={nodeHeading.summary}
          onClose={closeSheet}
        >
          <VisualizerNodeActions contact={nodeContact} />
          <VisualizerNodeDetails {...nodeInfo} />
        </VisualizerSheet>
      )}

      {showHoverCard && (
        <VisualizerTooltip
          activeNodeId={hoveredNodeId}
          canonicalNodes={data.canonicalNodes}
          canonicalNeighborIds={data.canonicalNeighborIds}
          renderedNodeIds={data.renderedNodeIds}
        />
      )}
    </div>
  );
}
