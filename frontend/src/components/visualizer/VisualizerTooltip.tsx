import type { PacketNetworkNode } from '../../networkGraph/packetNetworkGraph';
import { EmptyState, Section } from '@/othex/ui';
import { formatRelativeTime } from './shared';

interface VisualizerTooltipProps {
  activeNodeId: string | null;
  canonicalNodes: Map<string, PacketNetworkNode>;
  canonicalNeighborIds: Map<string, string[]>;
  renderedNodeIds: Set<string>;
}

interface NeighborView {
  id: string;
  name: string;
  ambiguousNames?: string[];
  hidden: boolean;
}

interface NodeView {
  node: PacketNetworkNode;
  name: string;
  neighbors: NeighborView[];
}

function displayName(node: Pick<PacketNetworkNode, 'id' | 'name' | 'type'>): string {
  return node.name || (node.type === 'self' ? 'Me' : node.id.slice(0, 8));
}

/** Everything the hover card and the node sheet show about one node. */
export function describeVisualizerNode({
  activeNodeId,
  canonicalNodes,
  canonicalNeighborIds,
  renderedNodeIds,
}: VisualizerTooltipProps): NodeView | null {
  if (!activeNodeId) return null;
  const node = canonicalNodes.get(activeNodeId);
  if (!node) return null;

  const neighbors = (canonicalNeighborIds.get(activeNodeId) ?? [])
    .map((nid): NeighborView | null => {
      const neighbor = canonicalNodes.get(nid);
      if (!neighbor) return null;
      return {
        id: nid,
        name: displayName(neighbor),
        ambiguousNames: neighbor.ambiguousNames,
        hidden: !renderedNodeIds.has(nid),
      };
    })
    .filter((neighbor): neighbor is NeighborView => neighbor !== null);

  return { node, name: displayName(node), neighbors };
}

function typeText(node: PacketNetworkNode): string {
  return `Type: ${node.type}${node.isAmbiguous ? ' (ambiguous)' : ''}`;
}

function IdentityLines({ node }: { node: PacketNetworkNode }) {
  return (
    <>
      {node.probableIdentity && <div>Probably: {node.probableIdentity}</div>}
      {node.ambiguousNames && node.ambiguousNames.length > 0 && (
        <div>
          {node.probableIdentity ? 'Other possible: ' : 'Possible: '}
          {node.ambiguousNames.join(', ')}
        </div>
      )}
    </>
  );
}

function ActivityLines({ node }: { node: PacketNetworkNode }) {
  if (node.type === 'self') return null;
  return (
    <div>
      <div>Last active: {formatRelativeTime(node.lastActivity)}</div>
      {node.lastActivityReason && <div>Reason: {node.lastActivityReason}</div>}
    </div>
  );
}

function NeighborList({ neighbors }: { neighbors: NeighborView[] }) {
  return (
    <ul className="flex flex-col gap-0.5">
      {neighbors.map((neighbor) => (
        <li key={neighbor.id}>
          {neighbor.name}
          {neighbor.hidden && <span className="text-faint"> (hidden)</span>}
          {neighbor.ambiguousNames && neighbor.ambiguousNames.length > 0 && (
            <span className="text-faint"> ({neighbor.ambiguousNames.join(', ')})</span>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Small hover card (mouse only) in the top-right corner. */
export function VisualizerTooltip(props: VisualizerTooltipProps) {
  const view = describeVisualizerNode(props);
  if (!view) return null;
  const { node, name, neighbors } = view;

  return (
    <div className="absolute right-3 top-3 z-10 max-h-[calc(100%-1.5rem)] max-w-72 overflow-y-auto rounded-othex bg-surface-2 p-3 text-xs text-muted-foreground">
      <div className="flex flex-col gap-2">
        <div>
          <div className="text-sm text-foreground">{name}</div>
          <div>ID: {node.id}</div>
          <div>{typeText(node)}</div>
          <IdentityLines node={node} />
        </div>
        <ActivityLines node={node} />
        {neighbors.length > 0 && (
          <div>
            <div className="mb-0.5">Traffic exchanged with:</div>
            <div className="pl-3">
              <NeighborList neighbors={neighbors} />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** Sheet title and summary line for the selected node. */
export function getVisualizerNodeHeading(props: VisualizerTooltipProps): {
  title: string;
  summary: string | null;
} {
  const view = describeVisualizerNode(props);
  if (!view) return { title: 'Node', summary: null };
  const { node, name } = view;
  const kind = `${node.type === 'self' ? 'This radio' : node.type}${
    node.isAmbiguous ? ' (ambiguous)' : ''
  }`;
  const active = node.type === 'self' ? '' : ` · active ${formatRelativeTime(node.lastActivity)}`;
  return { title: name, summary: `${kind}${active}` };
}

/** Body of the selected-node sheet: summary lines first, neighbors nested. */
export function VisualizerNodeDetails(props: VisualizerTooltipProps) {
  const view = describeVisualizerNode(props);
  if (!view) {
    return <EmptyState text="This node is no longer on the graph." className="py-6" />;
  }
  const { node, neighbors } = view;
  const hiddenCount = neighbors.filter((neighbor) => neighbor.hidden).length;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-0.5">
        <IdentityLines node={node} />
        {node.lastActivityReason && node.type !== 'self' && (
          <div>Reason: {node.lastActivityReason}</div>
        )}
        <div className="break-all text-xs text-faint">ID: {node.id}</div>
      </div>
      {neighbors.length > 0 ? (
        <Section
          title="Traffic exchanged with"
          summary={`${neighbors.length} node${neighbors.length === 1 ? '' : 's'}${
            hiddenCount > 0 ? `, ${hiddenCount} hidden` : ''
          }`}
          className="bg-surface-3"
        >
          <NeighborList neighbors={neighbors} />
        </Section>
      ) : (
        <div className="text-xs text-faint">No traffic exchanged yet.</div>
      )}
    </div>
  );
}
