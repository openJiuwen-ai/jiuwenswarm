/**
 * Unified workspace AssetClient abstraction (E12 + E13).
 *
 * - Enterprise mode (`control_plane`): communicates directly with control-plane
 *   `/manager-api/v1/workspace-assets/*`, completely bypassing `agent-gateway`.
 * - Personal single-host mode (`embedded`): communicates with the local
 *   embedded `/api/workspace-assets/*` endpoint with the exact same interface.
 */

export type WorkspaceAssetType = 'skill' | 'expert' | 'connector' | 'plugin';

export type WorkspaceAssetSyncStatus =
  | 'available'
  | 'installed'
  | 'update_available'
  | 'delisted'
  | 'assignment_revoked';

export interface WorkspaceAssetCatalogItem {
  asset_type: WorkspaceAssetType;
  asset_id: string;
  display_name: string;
  description: string;
  source: 'preset' | 'marketplace' | 'personal' | string;
  catalog_version: string | null;
  installed_version: string | null;
  installed: boolean;
  sync_status: WorkspaceAssetSyncStatus;
  dependencies: string[];
  missing_dependencies: string[];
  can_delete_personal: boolean;
}

export interface WorkspaceAssetCatalogResponse {
  tenant_id: string;
  user_id: string;
  assistant_id: string;
  items: WorkspaceAssetCatalogItem[];
}

export interface WorkspaceAssetScope {
  tenantId?: string;
  assistantId?: string;
  assetType?: WorkspaceAssetType;
}

export interface AssetClient {
  readonly mode: 'control_plane' | 'embedded';
  listCatalog(scope?: WorkspaceAssetScope): Promise<WorkspaceAssetCatalogResponse>;
  installFromCatalog(params: {
    assetType: WorkspaceAssetType;
    assetId: string;
    tenantId?: string;
    assistantId?: string;
  }): Promise<Record<string, unknown>>;
  uploadZip(params: {
    assetType: WorkspaceAssetType;
    file: Blob | File;
    filename?: string;
    tenantId?: string;
    assistantId?: string;
  }): Promise<Record<string, unknown>>;
  deleteAsset(params: {
    assetType: WorkspaceAssetType;
    assetId: string;
    tenantId?: string;
    assistantId?: string;
    personalOnly?: boolean;
  }): Promise<{ deleted: boolean; asset_type: string; asset_id: string }>;
}

export interface CreateAssetClientOptions {
  mode: 'control_plane' | 'embedded';
  baseUrl?: string;
  fetcher?: typeof fetch;
}

async function parseJsonOrThrow<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let message = `Workspace asset request failed (${response.status})`;
    try {
      const err = (await response.json()) as { detail?: string | { code?: string; message?: string } };
      if (typeof err?.detail === 'string') message = err.detail;
      else if (err?.detail?.message) message = `${err.detail.code ?? 'error'}: ${err.detail.message}`;
    } catch {
      // ignore non-JSON error payload
    }
    throw new Error(message);
  }
  return response.json() as Promise<T>;
}

class HttpAssetClient implements AssetClient {
  readonly mode: 'control_plane' | 'embedded';
  private readonly baseUrl: string;
  private readonly fetcher: typeof fetch;

  constructor(mode: 'control_plane' | 'embedded', baseUrl: string, fetcher: typeof fetch) {
    this.mode = mode;
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.fetcher = fetcher;
  }

  async listCatalog(scope: WorkspaceAssetScope = {}): Promise<WorkspaceAssetCatalogResponse> {
    const query = new URLSearchParams();
    if (scope.tenantId) query.set('tenant_id', scope.tenantId);
    if (scope.assistantId) query.set('assistant_id', scope.assistantId);
    if (scope.assetType) query.set('asset_type', scope.assetType);
    const suffix = query.toString() ? `?${query.toString()}` : '';
    const response = await this.fetcher(`${this.baseUrl}/catalog${suffix}`, {
      method: 'GET',
      credentials: 'include',
    });
    return parseJsonOrThrow<WorkspaceAssetCatalogResponse>(response);
  }

  async installFromCatalog(params: {
    assetType: WorkspaceAssetType;
    assetId: string;
    tenantId?: string;
    assistantId?: string;
  }): Promise<Record<string, unknown>> {
    const response = await this.fetcher(`${this.baseUrl}/install`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tenant_id: params.tenantId ?? null,
        assistant_id: params.assistantId ?? 'default',
        asset_type: params.assetType,
        asset_id: params.assetId,
      }),
    });
    return parseJsonOrThrow<Record<string, unknown>>(response);
  }

  async uploadZip(params: {
    assetType: WorkspaceAssetType;
    file: Blob | File;
    filename?: string;
    tenantId?: string;
    assistantId?: string;
  }): Promise<Record<string, unknown>> {
    const form = new FormData();
    form.append('asset_type', params.assetType);
    form.append('assistant_id', params.assistantId ?? 'default');
    if (params.tenantId) form.append('tenant_id', params.tenantId);
    form.append('file', params.file, params.filename ?? `${params.assetType}.zip`);
    const response = await this.fetcher(`${this.baseUrl}/upload`, {
      method: 'POST',
      credentials: 'include',
      body: form,
    });
    return parseJsonOrThrow<Record<string, unknown>>(response);
  }

  async deleteAsset(params: {
    assetType: WorkspaceAssetType;
    assetId: string;
    tenantId?: string;
    assistantId?: string;
    personalOnly?: boolean;
  }): Promise<{ deleted: boolean; asset_type: string; asset_id: string }> {
    const query = new URLSearchParams();
    if (params.tenantId) query.set('tenant_id', params.tenantId);
    if (params.assistantId) query.set('assistant_id', params.assistantId);
    if (params.personalOnly) query.set('personal_only', 'true');
    const suffix = query.toString() ? `?${query.toString()}` : '';
    const response = await this.fetcher(
      `${this.baseUrl}/declarations/${encodeURIComponent(params.assetType)}/${encodeURIComponent(params.assetId)}${suffix}`,
      {
        method: 'DELETE',
        credentials: 'include',
      },
    );
    return parseJsonOrThrow(response);
  }
}

export function createAssetClient(options: CreateAssetClientOptions): AssetClient {
  const fetcher = options.fetcher ?? ((...args) => fetch(...args));
  const defaultBase =
    options.mode === 'control_plane'
      ? '/manager-api/v1/workspace-assets'
      : '/api/workspace-assets';
  return new HttpAssetClient(options.mode, options.baseUrl ?? defaultBase, fetcher);
}

/**
 * Resolve configurable UI default locale (eliminating hardcoded "en" default).
 * Priority: explicit user saved preference -> deployment configured default -> browser language -> "zh".
 */
export function resolveDefaultLocale(params: {
  savedLocale?: string | null;
  configuredDefault?: string | null;
  browserLocale?: string | null;
}): 'zh' | 'en' {
  const normalize = (value?: string | null): 'zh' | 'en' | null => {
    const trimmed = String(value ?? '').trim().toLowerCase();
    if (!trimmed) return null;
    if (trimmed.startsWith('zh')) return 'zh';
    if (trimmed.startsWith('en')) return 'en';
    return null;
  };
  return (
    normalize(params.savedLocale) ??
    normalize(params.configuredDefault) ??
    normalize(params.browserLocale) ??
    'zh'
  );
}
