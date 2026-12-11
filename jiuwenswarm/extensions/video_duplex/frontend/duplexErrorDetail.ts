/** Read known error fields only: RPC payloads may also contain private request data. */
function errorRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' ? value as Record<string, unknown> : {};
}

export function readableError(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value && typeof value === 'object') {
    const error = errorRecord(value), nested = errorRecord(error.error);
    const message = [error.message, error.detail, error.error, nested.message, nested.detail, error.code, nested.code]
      .find(item => (typeof item === 'string' && item.trim()) || typeof item === 'number');
    return String(message ?? '服务未提供具体原因');
  }
  return String(value || '服务未提供具体原因');
}

/** Cause facts exclude diagnostic identifiers, including context in preformatted messages. */
export function duplexErrorFacts(error: unknown) {
  const data = errorRecord(error), payload = errorRecord(data.payload);
  const sources = [data, payload, errorRecord(data.error), errorRecord(payload.error)];
  const field = (name: string) => sources.map(source => source[name])
    .filter((value): value is string | number => typeof value === 'string' || typeof value === 'number');
  const messages = [typeof error === 'string' ? error : undefined,
    ...sources.flatMap(source => [source.message, source.detail, typeof source.error === 'string' ? source.error : undefined])]
    .filter((value): value is string => typeof value === 'string');
  const clean = (text: string) => text.replace(
    /\b(?:(?:request|event|response|call|input|session|run|correlation|trace)[_-]?id|param|method|stage|name|domain|from|to|operation)\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,\];}]+)/gi, '',
  );
  const codes = field('code'), statuses = field('status'), names = [...field('name'), ...field('type')];
  return { codes, statuses, names, text: [...messages.map(clean), ...codes, ...names].join(' ') };
}

/** Keep transport and provider identifiers instead of reducing errors to message alone. */
export function duplexErrorDetail(value: unknown, context: Record<string, unknown> = {}): string {
  const record = errorRecord(value);
  const payload = errorRecord(record.payload);
  const nested = errorRecord(record.error || payload.error);
  const message = [value, record.message, record.detail, record.error, nested.message, nested.detail, payload.message,
    payload.error].find((item) => typeof item === 'string' && item.trim()) as string | undefined;
  const cause = [nested.message, nested.detail, payload.message, payload.error]
    .find((item) => typeof item === 'string' && item.trim() && item !== message);
  const fields = { type: record.type || record.name || nested.type,
    code: record.code || nested.code || payload.code, provider_code: record.code ? nested.code : undefined,
    param: record.param || nested.param, status: record.status || nested.status || payload.status,
    event_id: record.event_id || nested.event_id,
    request_id: record.request_id || record.requestId || payload.request_id || nested.request_id,
    ...Object.fromEntries(Object.entries(context).filter(([, item]) => item !== undefined && item !== null)) };
  const identifiers = Object.entries(fields)
    .filter(([, item]) => (typeof item === 'string' && item !== '') || typeof item === 'number')
    .map(([key, item]) => `${key}=${String(item).slice(0, 200)}`);
  return `${[message || '服务未提供具体原因', cause].filter(Boolean).join('；').slice(0, 1500)}${identifiers.length ? ` [${identifiers.join(', ')}]` : ''}`;
}

