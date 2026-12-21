/**
 * Which visualizer sheet is open. Only one at a time: opening one closes the others.
 */

export type VisualizerSheetId = 'controls' | 'legend' | 'node';
export type VisualizerSheetState = VisualizerSheetId | null;

export type VisualizerSheetAction =
  | { type: 'open'; sheet: VisualizerSheetId }
  | { type: 'toggle'; sheet: VisualizerSheetId }
  | { type: 'close' }
  /** A node was tapped (id) or let go (null) on the graph. */
  | { type: 'select-node'; nodeId: string | null };

export function visualizerSheetReducer(
  state: VisualizerSheetState,
  action: VisualizerSheetAction
): VisualizerSheetState {
  switch (action.type) {
    case 'open':
      return action.sheet;
    case 'toggle':
      return state === action.sheet ? null : action.sheet;
    case 'close':
      return null;
    case 'select-node':
      if (action.nodeId) return 'node';
      return state === 'node' ? null : state;
  }
}
