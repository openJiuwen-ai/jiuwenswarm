import type { DesignerExecutionGraph } from './executionGraphTypes';

export const DESIGNER_PREVIEW_GRAPH_ID = 'preview_bootstrap';

export function isDesignerPreviewGraph(
  graph: Pick<DesignerExecutionGraph, 'graph_id'> | null | undefined,
): boolean {
  const id = String(graph?.graph_id || '');
  return id === DESIGNER_PREVIEW_GRAPH_ID || id.startsWith('preview_');
}
