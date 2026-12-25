export function screenCaptureFailure(error: unknown) {
  const native = error !== null && typeof error === 'object' ? error as { name?: unknown; message?: unknown } : null;
  const errorType = typeof native?.name === 'string' ? native.name : 'UnknownError';
  const nativeMessage = typeof native?.message === 'string' && native.message.trim()
    ? native.message
    : typeof error === 'string' && error.trim() ? error : '(no native message)';
  const reasons: Record<string, string> = {
    NotAllowedError: 'permissionOrCancel',
    AbortError: 'aborted',
    NotReadableError: 'unreadable',
    InvalidStateError: 'invalidState',
    SecurityError: 'security',
  };
  return { errorType, nativeMessage, reasonKey: reasons[errorType] || 'unknown' };
}

