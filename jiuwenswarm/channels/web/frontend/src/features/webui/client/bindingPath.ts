const FORBIDDEN = new Set(['__proto__', 'prototype', 'constructor']);

/** Segments are literal keys. Empty paths are allowed for a whole source value. */
export function validBindingPath(value: unknown): value is string[] {
  if (!Array.isArray(value) || value.length > 8) return false;
  for (const part of value) {
    if (typeof part !== 'string' || !part.trim() || FORBIDDEN.has(part)) return false;
  }
  return true;
}

export function pathsOverlap(left: readonly string[], right: readonly string[]): boolean {
  return left.slice(0, Math.min(left.length, right.length)).every((part, index) => part === right[index]);
}
