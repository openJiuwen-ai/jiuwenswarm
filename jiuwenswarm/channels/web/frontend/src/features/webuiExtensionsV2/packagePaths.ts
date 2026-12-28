export const deploymentPathPattern = /^(?:\/(?!\.{1,2}(?:\/|$))[a-zA-Z0-9._~-]+)*$/;
export const activationPattern = /^(?:[a-f0-9]{32}|[a-f0-9]{64})$/;
export const identityPattern = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/;
// Core validates versions. The Web resource route requires one non-hidden path segment.
export const versionPattern = /^(?!\.)[a-zA-Z0-9.+-]+$/;
const assetPattern = /^(.*)\/webui\/releases\/[a-f0-9]{64}\/packages\/([^/]+)\/([^/]+)\/(assets\/.*)$/;

export function validPackagePath(value: unknown): value is string {
  return typeof value === 'string' && value.startsWith('assets/') && value.length <= 512
    && value.split('/').every((segment) => segment.length > 0 && segment !== '.' && segment !== '..'
      && /^[A-Za-z0-9._-]+$/.test(segment));
}

/** The package a resource published with the page packages belongs to; null for any other address. */
export function parsePublishedAsset(url: string) {
  const match = assetPattern.exec(url);
  if (
    !match ||
    !deploymentPathPattern.test(match[1]) ||
    !identityPattern.test(match[2]) ||
    !versionPattern.test(match[3].replace('%2B', '+')) ||
    !validPackagePath(match[4])
  )
    return null;
  return { prefix: match[1], id: match[2], version: match[3].replaceAll('%2B', '+'), path: match[4] };
}

export function publishedWebUIAssetPackage(url: string): string | null {
  return parsePublishedAsset(url)?.id ?? null;
}

export function isPublishedWebUIAsset(url: string): boolean {
  return publishedWebUIAssetPackage(url) !== null;
}
