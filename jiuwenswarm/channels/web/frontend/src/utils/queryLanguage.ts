/** Query-language detector shared with backend `detect_query_language`.

CJK share of counted letters at least 25% is Chinese; otherwise ASCII letters
are English. Symbols, digits, and empty text return null so the caller can
fall back to the preference language. Kana, Hangul, and accented Latin are
not counted.
*/
export function detectQueryLanguage(text: string): 'zh' | 'en' | null {
  const stripped = (text || '').trim();
  if (!stripped) return null;
  let cjk = 0;
  let latin = 0;
  for (const ch of stripped) {
    const code = ch.codePointAt(0) ?? 0;
    if (code >= 0x4e00 && code <= 0x9fff) cjk += 1;
    else if (code < 128 && /[A-Za-z]/.test(ch)) latin += 1;
  }
  const total = cjk + latin;
  if (total === 0) return null;
  return cjk / total >= 0.25 ? 'zh' : 'en';
}

/** Preference code already synced into the client (`zh` / `en`). */
export function normalizePreferenceLanguage(raw: string | undefined | null): 'zh' | 'en' {
  return (raw || '').toLowerCase().startsWith('en') ? 'en' : 'zh';
}
