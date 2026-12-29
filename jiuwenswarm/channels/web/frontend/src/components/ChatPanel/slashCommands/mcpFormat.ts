import i18n from '../../../i18n';
import type { McpServerItem } from '../../../types/message';

/** 列表：标题 + 每条「名字 — 接入方式 — 启用状态」 */
export function formatMcpList(items: McpServerItem[]): string {
  if (!items.length) return i18n.t('chat.slash.mcpEmpty');
  const lines = items.map((item) => {
    const enabledLabel = item.enabled
      ? i18n.t('chat.slash.mcpEnabled')
      : i18n.t('chat.slash.mcpDisabled');
    const base = `- ${item.name} — ${item.transport ?? ''} — ${enabledLabel}`;
    const description = item.description?.trim();
    return description ? `${base} — ${description}` : base;
  });
  return `${i18n.t('chat.slash.mcpListTitle', { total: items.length })}\n${lines.join('\n')}`;
}

/** 详情：配置字段逐行展示；工具数取不到时显示「暂不可用」 */
export function formatMcpDetail(item: McpServerItem): string {
  const lines = [item.name];
  const description = item.description?.trim();
  if (description) lines.push(`${i18n.t('chat.slash.mcpFieldDescription')}: ${description}`);
  lines.push(
    `${i18n.t('chat.slash.mcpTransport')}: ${item.transport ?? ''}`,
    `enabled: ${item.enabled ? 'true' : 'false'}`,
  );
  if (item.url) lines.push(`url: ${item.url}`);
  const toolsLabel = item.tool_count_status === 'unavailable'
    ? i18n.t('chat.slash.mcpToolsUnavailable')
    : String(item.tool_count ?? 0);
  lines.push(`${i18n.t('chat.slash.mcpTools')}: ${toolsLabel}`);
  return lines.join('\n');
}

const MCP_ERROR_COPY_KEYS: Record<string, string> = {
  MCP_BAD_REQUEST: 'mcpBadRequest',
  MCP_NOT_FOUND: 'mcpNotFound',
  MCP_FORBIDDEN_ACTION: 'mcpForbiddenAction',
  MCP_CONFIG_UNAVAILABLE: 'mcpConfigUnavailable',
  MCP_INTERNAL: 'mcpInternal',
  METHOD_NOT_FOUND: 'mcpMethodNotFound',
  AGENT_SERVER_TIMEOUT: 'mcpTimeout',
  REQUEST_TIMEOUT: 'mcpTimeout',
  SERVICE_UNAVAILABLE: 'mcpUnavailable',
};

/** 错误只按 code 取文案；未登记的 code 一律兜底通用失败 */
export function formatMcpError(error: unknown): string {
  const code = (error as { code?: string } | null)?.code;
  const key = (code && MCP_ERROR_COPY_KEYS[code]) || 'mcpFailed';
  return i18n.t(`chat.slash.${key}`);
}
