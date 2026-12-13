function indentJsonTokens(text: string): string {
  const parts: string[] = [];
  let depth = 0;
  let previous = '';
  // Match a complete quoted string before treating its contents as punctuation.
  const tokens = /"(?:[^"\\]|\\.)*"|[{}\[\],:]|[^{}\[\],:"\s]+/g;
  for (const [token] of text.matchAll(tokens)) {
    const closing = token === '}' || token === ']';
    const afterOpening = previous === '{' || previous === '[';
    if (closing) depth -= 1;
    if (previous === ',' || (afterOpening && !closing) || (closing && !afterOpening)) {
      parts.push('\n', '  '.repeat(depth));
    } else if (previous === ':') {
      parts.push(' ');
    }
    parts.push(token);
    if (token === '{' || token === '[') depth += 1;
    previous = token;
  }
  return parts.join('');
}

// Validate the grammar, then reformat only whitespace so every numeric literal survives intact.
export function formatJsonPreview(source: string, kind: 'json' | 'jsonl'): string | null {
  try {
    if (kind === 'jsonl') {
      const lines = source.split(/\r?\n/).filter(Boolean);
      for (const line of lines) JSON.parse(line);
      return indentJsonTokens('[' + lines.join(',') + ']');
    }
    JSON.parse(source);
    return indentJsonTokens(source);
  } catch {
    return null;
  }
}
