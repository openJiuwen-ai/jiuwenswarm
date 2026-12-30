import { isRecord } from '../webui/protocol/utils';
import { deploymentPathPattern } from './packagePaths';

export const WEBUI_STARTUP_ID = 'workswarm-webui-startup';
const indexPattern = /^(.*)\/webui\/releases\/([a-f0-9]{64})\/index\.json$/;

export interface WebUIStartup {
  schemaVersion: 1;
  indexUrl: string | null;
  builtin_conflicts?: { zh: string; en: string }[];
  deploymentPath?: string;
  beforeWorkspace?: boolean;
  staticAppearance?: boolean;
}

export const standardStartup: WebUIStartup = Object.freeze({ schemaVersion: 1, indexUrl: null });

export function releasePath(indexUrl: string) {
  const match = indexPattern.exec(indexUrl);
  if (!match || !deploymentPathPattern.test(match[1])) throw new Error('Invalid WebUI release path');
  return { prefix: match[1], revision: match[2] };
}

export function webUIDeploymentPath(startup: WebUIStartup | null | undefined): string {
  return startup?.indexUrl ? releasePath(startup.indexUrl).prefix : startup?.deploymentPath ?? '';
}

export function parseWebUIStartup(value: unknown): WebUIStartup {
  if (!isRecord(value) || value.schemaVersion !== 1
    || (value.builtin_conflicts !== undefined && (!Array.isArray(value.builtin_conflicts)
      || value.builtin_conflicts.some(item => !isRecord(item) || typeof item.zh !== 'string' || typeof item.en !== 'string')))
    || (value.beforeWorkspace !== undefined && typeof value.beforeWorkspace !== 'boolean')
    || (value.staticAppearance !== undefined && typeof value.staticAppearance !== 'boolean')
    || (value.indexUrl !== null && typeof value.indexUrl !== 'string')
    || (value.deploymentPath !== undefined && (typeof value.deploymentPath !== 'string'
      || !deploymentPathPattern.test(value.deploymentPath)))) {
    throw new Error('Invalid WebUI startup descriptor');
  }
  if (typeof value.indexUrl === 'string') {
    const { prefix } = releasePath(value.indexUrl);
    if (value.deploymentPath !== undefined && prefix !== value.deploymentPath) {
      throw new Error('Invalid WebUI deployment path');
    }
  }
  return value as unknown as WebUIStartup;
}

/** A pending publication may provide the deployment prefix but cannot authorize a workspace yet. */
export function readStartupDescriptor(doc: Document): { startup: WebUIStartup | null; prefix?: string } {
  const embedded = doc.getElementById(WEBUI_STARTUP_ID);
  if (!embedded) return { startup: doc.location?.protocol === 'file:' ? standardStartup : null };
  const value: unknown = JSON.parse(embedded.textContent ?? '');
  if (isRecord(value) && Object.keys(value).every((key) => key === 'deploymentPath')) {
    const prefix = value.deploymentPath;
    if (prefix === undefined) return { startup: null };
    if (typeof prefix !== 'string' || !deploymentPathPattern.test(prefix)) throw new Error('Invalid WebUI deployment path');
    return { startup: null, prefix };
  }
  const startup = parseWebUIStartup(value);
  return { startup, prefix: webUIDeploymentPath(startup) };
}

export function readWebUIStartup(doc: Document): WebUIStartup | null {
  return readStartupDescriptor(doc).startup;
}
