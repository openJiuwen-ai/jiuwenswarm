/** Localize canvas feedback without translating provider diagnostics or stored run history. */
export function musicFeedback(message: string, translate: (key: string, args?: { reason: string }) => string): string {
  // Strip only the handler's outer message. Provider diagnostics may repeat either literal.
  const prefix = 'BGM generation failed: ';
  const suffix = ' - using a silent track';
  if (message.startsWith(prefix) && message.endsWith(suffix)) {
    const reason = message.slice(prefix.length, -suffix.length);
    return reason ? translate('designer.run.musicFallback', { reason }) : message;
  }
  return message.includes('Music generation is switched off.') ? translate('designer.run.musicDisabled') : message;
}
