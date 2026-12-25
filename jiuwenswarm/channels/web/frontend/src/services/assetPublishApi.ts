import { webRequest } from './webClient';
import { getValidFederationToken } from '../auth/manager/userLogin';
import { getStoredOAuthProvider, getStoredOAuthToken } from '../utils/gitcodeOAuth';
import type {
  AssetReference,
  PublishDescription,
  PublishDraft,
  PublishMetadata,
  PublishRecord,
} from '../types/assetPublish';
export type PublishAuthMode = 'gitcode' | 'keycloak';

function request<T>(
  method: string,
  params: Record<string, unknown>,
  authMode: PublishAuthMode = 'gitcode',
  publishSessionId?: string,
) {
  let auth;
  if (authMode === 'keycloak' && method === 'commit') {
    const federation = getValidFederationToken();
    if (!federation) return Promise.reject({ code: 'PUBLISH_CREDENTIAL_REQUIRED' });
    auth = {
      access_token: federation.access_token,
      oauth_provider: 'keycloak',
      connection_id: federation.connection_id,
    };
  } else if (authMode === 'gitcode') {
    auth = { access_token: getStoredOAuthToken(), oauth_provider: getStoredOAuthProvider() };
  }
  return webRequest<T>(
    `assets.publish.${method}`,
    {
      ...params,
      ...(auth ? { auth } : {}),
    },
    { timeoutMs: 75_000, ...(authMode === 'keycloak' && publishSessionId ? { publishSessionId } : {}) },
  );
}
export const assetPublishApi = {
  authMode: () => webRequest<{ auth_mode: PublishAuthMode }>('marketplace.auth_mode', {}, { timeoutMs: 8000 }),
  describe: (ref: AssetReference, authMode?: PublishAuthMode, sessionId?: string) =>
    request<PublishDescription>('describe', ref, authMode, sessionId),
  prepare: (
    ref: AssetReference,
    metadata: PublishMetadata,
    targetAssetId: string,
    force: boolean,
    authMode?: PublishAuthMode,
    packJobId?: string,
    sessionId?: string,
  ) =>
    request<PublishDraft | { pack_instructions: { text: string; digest: string } }>('prepare', {
      ...ref,
      metadata: { ...metadata, tags: metadata.tags.filter(Boolean), ...(packJobId ? { pack_job_id: packJobId } : {}) },
      ...(targetAssetId.trim() ? { target_asset_id: targetAssetId.trim() } : {}),
      force,
    }, authMode, sessionId),
  commit: (draftId: string, requestId: string, authMode?: PublishAuthMode, sessionId?: string) =>
    request<PublishRecord>('commit', { draft_id: draftId, request_id: requestId }, authMode, sessionId),
  status: (operationId: string, authMode?: PublishAuthMode, sessionId?: string) =>
    request<PublishRecord>('status', { operation_id: operationId }, authMode, sessionId),
  records: (ref: AssetReference, authMode?: PublishAuthMode, sessionId?: string) =>
    request<{ records: PublishRecord[] }>('records', ref, authMode, sessionId),
};
export { openAssetPublish } from '../features/assetPublishEvents';
