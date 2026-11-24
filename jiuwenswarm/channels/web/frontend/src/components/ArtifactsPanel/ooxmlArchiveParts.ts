import type JSZip from 'jszip';

/**
 * OPC addresses parts with '/', but Windows packagers (.NET Framework
 * ZipFile.CreateFromDirectory, PowerShell 5.1 Compress-Archive) store the
 * platform separator, so `ppt\slides\slide1.xml` never matches a target.
 */
export function normalizeOoxmlPartName(name: string): string {
  return name.replace(/\\/g, '/');
}

function isUnsafeOoxmlPartName(path: string): boolean {
  return path.includes('..') || path.startsWith('/');
}

/** Index entries by conforming part name; a conforming spelling wins a duplicate. */
export function indexOoxmlArchiveParts(entries: Iterable<JSZip.JSZipObject>): Map<string, JSZip.JSZipObject> {
  const parts = new Map<string, JSZip.JSZipObject>();
  for (const entry of entries) {
    if (entry.dir) continue;
    const path = normalizeOoxmlPartName(entry.name);
    if (isUnsafeOoxmlPartName(path)) throw new Error('The archive contains an unsafe path');
    if (!parts.has(path) || path === entry.name) parts.set(path, entry);
  }
  return parts;
}
