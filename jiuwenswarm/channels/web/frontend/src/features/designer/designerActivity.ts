import type { DesignerNodeActivity, DesignerNodeState } from './executionGraphTypes';

export type DesignerActivityItem = {
  kind: string;
  text: string;
  tool: string;
  at?: number;
};

export function designerActivityItems(
  state: Pick<DesignerNodeState, 'activity' | 'activity_tail' | 'activity_log'> | null | undefined,
): DesignerActivityItem[] {
  const log = (state?.activity_log || [])
    .filter((item): item is DesignerNodeActivity => Boolean(item && typeof item === 'object'))
    .map((item) => ({
      kind: String(item.kind || 'stage'),
      text: String(item.text || '').trim(),
      tool: String(item.tool || '').trim(),
      ...(typeof item.at === 'number' ? { at: item.at } : {}),
    }))
    .filter((item) => item.text || item.tool);
  if (log.length > 0) return log.slice(-8);

  const tail = (state?.activity_tail || []).map((item) => String(item || '').trim()).filter(Boolean);
  if (tail.length > 0) {
    return tail.slice(-8).map((text, index, items) => {
      const latest = index === items.length - 1 ? state?.activity : null;
      return {
        kind: String(latest?.kind || 'stage'),
        text,
        tool: latest ? String(latest.tool || '').trim() : '',
        ...(typeof latest?.at === 'number' ? { at: latest.at } : {}),
      };
    });
  }

  const latest = state?.activity;
  if (!latest) return [];
  const text = String(latest.text || '').trim();
  const tool = String(latest.tool || '').trim();
  return text || tool
    ? [{
        kind: String(latest.kind || 'stage'),
        text,
        tool,
        ...(typeof latest.at === 'number' ? { at: latest.at } : {}),
      }]
    : [];
}
