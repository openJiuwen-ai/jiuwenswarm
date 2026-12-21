/** Localize canvas feedback without translating provider diagnostics or stored run history. */
export function musicFeedback(message: string, translate: (key: string, args?: { reason: string }) => string): string {
  if (message.includes('Music generation is switched off.')) {
    return translate('designer.run.musicDisabled');
  }
  const fallback = /^BGM generation failed: ([\s\S]+) - using a silent track$/.exec(message);
  return fallback ? translate('designer.run.musicFallback', { reason: fallback[1] }) : message;
}
