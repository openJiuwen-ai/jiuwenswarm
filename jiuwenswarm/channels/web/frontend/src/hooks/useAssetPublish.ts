import { generateUuidV4 } from '../utils/uuid';
import { webClient } from '../services/webClient';
import { useCallback, useEffect, useRef, useState } from 'react';
import { assetPublishApi, type PublishAuthMode } from '../services/assetPublishApi';
import {
  createCommitAttempt,
  publishTimestamp,
  isSubmissionLocked,
  shouldPollPublish,
  canRetrySkillPack,
  definitiveCommitRejection,
} from '../features/assetPublishState';
import { getValidFederationToken } from '../auth/manager/userLogin';
import { getStoredOAuthProvider, getStoredOAuthToken } from '../utils/gitcodeOAuth';
import { publishFailureKey } from '../features/assetPublishErrors';
import type {
  AssetReference,
  PublishDescription,
  PublishDraft,
  PublishMetadata,
  PublishRecord,
} from '../types/assetPublish';
export const PUBLISH_RESTORE_KEY = 'asset-publish-metadata';
export const emptyMetadata: PublishMetadata = {
  asset_name: '',
  display_name: '',
  version: '1.0.0',
  description: '',
  tags: [],
  version_desc: '',
  visibility: 'public',
};
const authScope = (mode: PublishAuthMode | null, owner?: string, workspace?: string) => {
  if (mode === null) return 'pending';
  if (mode === 'keycloak') return JSON.stringify(['keycloak', owner, workspace]);
  return `${getStoredOAuthProvider()}:${getStoredOAuthToken() || ''}`;
};
const normalizePublishMetadata = (reference: AssetReference, metadata: PublishMetadata): PublishMetadata =>
  reference.kind === 'skillpack' ? { ...metadata, visibility: 'public' } : metadata;
export function useAssetPublish(
  reference: AssetReference,
  restored?: PublishMetadata,
  mode: PublishAuthMode | null = 'gitcode',
  owner?: string,
  workspace?: string,
  publishSessionId?: string,
) {
  const readScope = useCallback(() => authScope(mode, owner, workspace), [mode, owner, workspace]);
  const [metadata, setMetadata] = useState<PublishMetadata>(
    normalizePublishMetadata(reference, restored || { ...emptyMetadata }),
  );
  const [targetAssetId, setTargetAssetId] = useState('');
  const [force, setForce] = useState(false);
  const [description, setDescription] = useState<PublishDescription | null>(null);
  const [pack, setPack] = useState<{ text: string; digest: string } | null>(null);
  const [draft, setDraft] = useState<PublishDraft | null>(null);
  const [record, setRecord] = useState<PublishRecord | null>(null);
  useEffect(() => {
    if (record) window.dispatchEvent(new window.Event('asset-publication-changed'));
  }, [record?.operation_id, record?.execution_status, record?.result?.publish_result]);
  const [records, setRecords] = useState<PublishRecord[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [scope, setScope] = useState(readScope);
  const readPortalCredential = useCallback(() => {
    const credential = mode === 'keycloak' && getValidFederationToken();
    return Boolean(credential && owner && credential.user_id === owner);
  }, [mode, owner]);
  const [portalCredential, setPortalCredential] = useState(readPortalCredential);
  const [attempted, setAttempted] = useState(false);
  const [submissionLocked, setSubmissionLocked] = useState(false);
  const [retryUncertain, setRetryUncertain] = useState(false);
  const activeSubmission = useRef<{ draftId?: string; operationId?: string } | null>(null);
  const updateSubmission = useCallback((next: PublishRecord) => {
    const active = activeSubmission.current;
    if (active && !(active.operationId === next.operation_id || (active.draftId && active.draftId === next.draft_id)))
      return false;
    const locked = isSubmissionLocked(next);
    activeSubmission.current = locked
      ? { draftId: next.draft_id || active?.draftId, operationId: next.operation_id }
      : null;
    setSubmissionLocked(locked);
    setRetryUncertain(false);
    setRecord(next);
    setRecords((previous) => [next, ...previous.filter((item) => item.operation_id !== next.operation_id)]);
    return true;
  }, []);
  const generation = useRef(0);
  const busyRef = useRef(false);
  const packJob = useRef('');
  const cancelPack = () => {
    const id = packJob.current;
    packJob.current = '';
    if (id) void webClient.request('app_market.install_cancel', { job_id: id }).catch(() => {});
  };
  const edited = useRef(!!restored);
  const attempt = useRef<ReturnType<typeof createCommitAttempt<PublishRecord>> | null>(null);
  const mounted = useRef(true);
  const current = useCallback(
    (version: number) => mounted.current && generation.current === version && readScope() === scope,
    [readScope, scope],
  );
  useEffect(() => {
    mounted.current = true;
    const sync = () => {
      setScope(readScope());
      setPortalCredential(readPortalCredential());
    };
    sync();
    const timer = window.setInterval(sync, 500);
    window.addEventListener('oauth-callback-complete', sync);
    window.addEventListener('storage', sync);
    window.addEventListener('focus', sync);
    return () => {
      mounted.current = false;
      cancelPack();
      generation.current++;
      window.clearInterval(timer);
      window.removeEventListener('storage', sync);
      window.removeEventListener('focus', sync);
      window.removeEventListener('oauth-callback-complete', sync);
    };
  }, [readScope, readPortalCredential]);
  const refresh = useCallback(async () => {
    if (!mode) return;
    const version = generation.current;
    try {
      if (!description || !description.can_publish) {
        const next = await assetPublishApi.describe(reference, mode, publishSessionId);
        if (!current(version)) return;
        setDescription(next);
        if (!edited.current) {
          setMetadata(normalizePublishMetadata(reference, { ...emptyMetadata, ...next.defaults }));
        }
      }
      if (mode === 'gitcode' && !getStoredOAuthToken()) {
        setError('');
        return;
      }
      const result = await assetPublishApi.records(reference, mode, publishSessionId);
      if (!current(version)) return;
      setRecords(result.records || []);
      const active = activeSubmission.current;
      if (active) {
        const recovered = result.records?.find(
          (item) => item.operation_id === active.operationId || (active.draftId && item.draft_id === active.draftId),
        );
        if (recovered && updateSubmission(recovered)) setError('');
      } else {
        const latest = result.records?.[0];
        if (latest) updateSubmission(latest);
        else setRecord(null);
        setError('');
      }
    } catch (failure) {
      if (current(version)) setError(publishFailureKey(failure));
    }
  }, [reference.kind, reference.local_id, current, description, mode, publishSessionId, updateSubmission]);
  useEffect(() => {
    generation.current++;
    cancelPack();
    setPack(null);
    setDraft(null);
    setRecord(null);
    setRecords([]);
    setDescription(null);
    setTargetAssetId('');
    setForce(false);
    setAttempted(false);
    activeSubmission.current = null;
    setSubmissionLocked(false);
    setRetryUncertain(false);
    attempt.current = null;
    busyRef.current = false;
    setBusy(false);
    const version = generation.current;
    if (!mode || readScope() !== scope) return;
    assetPublishApi
      .describe(reference, mode, publishSessionId)
      .then((result) => {
        if (!current(version)) return;
        setDescription(result);
        setRecords(result.records || []);
        if (result.records?.[0]) updateSubmission(result.records[0]);
        if (!edited.current) {
          setMetadata(normalizePublishMetadata(reference, { ...emptyMetadata, ...result.defaults }));
        }
        setError('');
      })
      .catch((failure) => {
        if (current(version)) setError(publishFailureKey(failure));
      });
  }, [scope, reference.kind, reference.local_id, current, mode, publishSessionId, readScope, updateSubmission]);
  useEffect(() => {
    if (description) return;
    return webClient.onStateChange((connection) => {
      if (connection === 'ready') void refresh();
    });
  }, [description, refresh]);
  useEffect(() => {
    if (!mode || !record || (!shouldPollPublish(record) && !retryUncertain)) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const version = generation.current;
    const poll = async () => {
      try {
        const next = await assetPublishApi.status(record.operation_id, mode, publishSessionId);
        if (!stopped && current(version)) {
          updateSubmission(next);
          setError('');
          if (!shouldPollPublish(next)) return;
        }
      } catch {
        if (!stopped && current(version)) setError('statusFailed');
      }
      if (!stopped && current(version)) timer = setTimeout(poll, 5000);
    };
    timer = setTimeout(poll, 2000);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [record?.operation_id, record?.execution_status, record?.stage, retryUncertain, current, mode, publishSessionId, updateSubmission]);
  const invalidate = () => {
    if (activeSubmission.current || busyRef.current) return false;
    edited.current = true;
    setPack(null);
    generation.current++;
    setDraft(null);
    setRecord(null);
    setAttempted(false);
    attempt.current = null;
    setError('');
    return true;
  };
  const edit = (patch: Partial<PublishMetadata>) => {
    if (!invalidate()) return;
    setMetadata((prev) => normalizePublishMetadata(reference, { ...prev, ...patch }));
  };
  const prepare = async (confirmed = false) => {
    if (!mode || busyRef.current || activeSubmission.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    setDraft(null);
    setRecord(null);
    setAttempted(false);
    attempt.current = null;
    const version = generation.current;
    try {
      let jobId: string | undefined;
      if (confirmed && pack && reference.kind === 'app') {
        const started = await webClient.request<{ job_id: string }>('app_market.pack', {
          app_id: reference.local_id, digest: pack.digest,
        });
        jobId = started.job_id;
        if (!current(version)) {
          await webClient.request('app_market.install_cancel', { job_id: jobId });
          return;
        }
        packJob.current = jobId;
        while (current(version)) {
          const job = await webClient.request<{ state: string; error?: { code?: string } }>(
            'app_market.install_status',
            { job_id: jobId },
          );
          if (job.state === 'done') break;
          if (!['queued', 'running'].includes(job.state)) {
            setError(job.error?.code?.startsWith('instruction_') ? job.error.code : 'packFailed');
            packJob.current = '';
            setPack(null);
            return;
          }
          await new Promise(resolve => window.setTimeout(resolve, 750));
        }
        if (!current(version)) return;
        packJob.current = '';
      }
      const result = await assetPublishApi.prepare(reference, metadata, targetAssetId, force, mode, jobId, publishSessionId);
      if (!current(version)) return;
      if ('pack_instructions' in result) setPack(result.pack_instructions);
      else {
        setPack(null);
        setDraft(result);
      }
    } catch (failure) {
      if (current(version)) {
        cancelPack();
        setPack(null);
        setError(confirmed ? 'packFailed' : publishFailureKey(failure));
      }
    } finally {
      if (current(version)) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };
  const commit = async () => {
    if (!mode || busyRef.current || !draft?.draft_id || !draft.can_submit || draft.errors?.length || record) return;
    if (draft.expires_at && publishTimestamp(draft.expires_at) <= Date.now() && !attempt.current) {
      setError('expired');
      setDraft(null);
      return;
    }
    if (!attempt.current) {
      const draftId = draft.draft_id;
      attempt.current = createCommitAttempt(generateUuidV4(), (requestId) =>
        assetPublishApi.commit(draftId, requestId, mode, publishSessionId),
      );
    }
    busyRef.current = true;
    setBusy(true);
    setAttempted(true);
    activeSubmission.current = { draftId: draft.draft_id };
    setSubmissionLocked(true);
    setError('');
    const version = generation.current;
    try {
      const next = await attempt.current.run();
      if (current(version)) {
        // The commit response belongs to this attempt even on servers omitting draft_id.
        activeSubmission.current = { draftId: draft.draft_id, operationId: next.operation_id };
        updateSubmission(next);
      }
    } catch (failure) {
      if (current(version)) {
        const failureKey = publishFailureKey(failure);
        const admissionRejected = mode === 'keycloak' && [
          'authRequired', 'publishCredentialRequired', 'publishIdentityMismatch', 'publishForbidden', 'publishModeUnsupported',
          'publishAuthUnavailable', 'publishHubMisconfigured', 'publishAudienceMismatch',
        ].includes(failureKey);
        const rejection = definitiveCommitRejection(failure);
        if (admissionRejected) {
          activeSubmission.current = null;
          setSubmissionLocked(false);
          setAttempted(false);
          setError(failureKey);
        } else if (rejection) {
          activeSubmission.current = null;
          setSubmissionLocked(false);
          attempt.current = null;
          setAttempted(false);
          setDraft(null);
          setError(rejection === 'expired' ? 'expired' : 'commitRejected');
        } else setError('commitUncertain');
      }
    } finally {
      if (current(version)) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };
  const retrySkillPack = async () => {
    if (mode !== 'gitcode' || reference.kind !== 'skillpack' || !record || !canRetrySkillPack(record) ||
      !getStoredOAuthToken() || busyRef.current || activeSubmission.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    const operationId = record.operation_id;
    activeSubmission.current = { operationId, draftId: record.draft_id || operationId };
    setSubmissionLocked(true);
    const version = generation.current;
    try {
      // Resume the persisted plan, not a new preflight: independently uploaded
      // members and uncertain upload IDs must remain owned by this operation.
      const next = await assetPublishApi.commit(record.draft_id || operationId, generateUuidV4(), mode);
      if (current(version)) updateSubmission(next);
    } catch (failure) {
      if (current(version)) {
        const failureKey = publishFailureKey(failure);
        if (definitiveCommitRejection(failure) || failureKey !== 'requestFailed') {
          updateSubmission(record);
          setError(failureKey);
        } else {
          // Keep this operation locked until its authoritative status is known.
          // A lost retry response must not cause another plan or upload attempt.
          setRetryUncertain(true);
          setError('commitUncertain');
        }
      }
    } finally {
      if (current(version)) {
        busyRef.current = false;
        setBusy(false);
      }
    }
  };
  return {
    metadata,
    edit,
    targetAssetId,
    setTargetAssetId: (value: string) => {
      if (!invalidate()) return;
      setTargetAssetId(value);
    },
    force,
    setForce: (value: boolean) => {
      if (!invalidate()) return;
      setForce(value);
    },
    description,
    pack,
    draft,
    record,
    records,
    setRecord: (next: PublishRecord) => {
      if (!activeSubmission.current && !busyRef.current) updateSubmission(next);
    },
    submissionLocked,
    busy,
    error,
    prepare,
    commit,
    retrySkillPack,
    refresh,
    attempted,
    loggedIn: mode === 'keycloak'
      ? portalCredential
      : mode === 'gitcode' && Boolean(getStoredOAuthToken()),
  };
}
